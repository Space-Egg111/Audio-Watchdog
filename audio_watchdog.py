"""Audio Watchdog — automatic ducking, pausing, auto-capping & 60fps PySide6 Quick Mixer."""

from __future__ import annotations

import asyncio
import collections
import comtypes
import ctypes
import json
import os
import sys
import threading
import time
import winreg

from PySide6.QtCore import QObject, QTimer, Qt, Signal
from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon
from pycaw.constants import AudioSessionState, DEVICE_STATE, EDataFlow
from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume, IAudioMeterInformation
from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager

import ui_theme as T
from audio_worker import (
    AudioBridgeWorker,
    MAX_BOOST_FACTOR,
    SharedGainState,
    format_app_name,
    hw_to_logical,
    logical_to_hw,
)
from mixer_flyout import (
    GlobalHotkeyManager,
    QuickMixerFlyout,
)
from settings_window import SettingsWindow


# ---------------------------------------------------------------------------
# Constants & Defaults
# ---------------------------------------------------------------------------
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
    "obs64.exe",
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

# Qt Bridge & References (populated on main thread)
_bridge = None
_qt_app = None
tray_icon = None
tray_menu = None
audio_worker = None
shared_gain = SharedGainState(1.0)
mixer_flyout = None
settings_window = None
running = True

# Debounce timer for settings saves
_config_save_timer = None

# Tray tooltip & icon state
_tray_status_text = "Idle"
_tray_icon_state = "idle"
_last_tray_tooltip_text = None
_tray_qicon_cache = {}
_tray_status_lock = threading.Lock()


class AppBridge(QObject):
    """Thread-safe signal bridge from background threads into the Qt main loop."""

    tray_status_sig = Signal(str, str)   # (status_text, icon_state)
    rebuild_menu_sig = Signal()
    toggle_flyout_sig = Signal()
    open_settings_sig = Signal()
    hotkey_status_sig = Signal()
    controls_changed_sig = Signal()
    settings_refresh_sig = Signal()
    flyout_refresh_sig = Signal()


def _emit_rebuild_menu():
    if _bridge is not None:
        _bridge.rebuild_menu_sig.emit()


def _emit_controls_changed():
    if _bridge is not None:
        _bridge.controls_changed_sig.emit()


def _emit_settings_refresh():
    if _bridge is not None:
        _bridge.settings_refresh_sig.emit()


def _emit_flyout_refresh():
    if _bridge is not None:
        _bridge.flyout_refresh_sig.emit()


# ---------------------------------------------------------------------------
# Runtime Controls
# ---------------------------------------------------------------------------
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
        _emit_rebuild_menu()
        _emit_controls_changed()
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
    log_event("MIC_GUARD", f"Mic guard {'enabled' if state else 'disabled'} ({source})")
    _emit_controls_changed()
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
    _emit_rebuild_menu()
    _emit_controls_changed()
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
    if _bridge is not None:
        _bridge.hotkey_status_sig.emit()


def reload_global_hotkeys():
    if hotkey_manager is None:
        return
    with CONFIG_LOCK:
        hk = dict(CONFIG.get("hotkeys", DEFAULT_HOTKEYS))
    hotkey_manager.reload_hotkeys(hk)
    _emit_rebuild_menu()


# ---------------------------------------------------------------------------
# Settings Management (100% backwards-compatible with existing settings.json)
# ---------------------------------------------------------------------------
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
    "saved_main_volume": 1.0,
}

CONFIG = {
    "run_on_startup": False,
    "current_profile": "Default",
    "default_start_volume": 0.5,
    "pinned_start_volumes": {},
    "app_boosts": {},
    "active_boost_gain": 1.0,
    "ignored_processes": list(DEFAULT_IGNORED_PROCESSES),
    "hide_ignored_in_flyout": False,
    "ui_theme": T.DEFAULT_THEME_KEY,
    "flyout_layout": "compact",
    "hotkeys": dict(DEFAULT_HOTKEYS),
    "profiles": {
        "Default": dict(DEFAULT_PROFILE),
    },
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
                    CONFIG["ui_theme"] = T.normalize_theme_key(CONFIG.get("ui_theme"))
                    CONFIG["flyout_layout"] = T.normalize_layout_key(CONFIG.get("flyout_layout"))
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
                    raw_boosts = CONFIG.get("app_boosts")
                    norm_boosts = {}
                    if isinstance(raw_boosts, dict):
                        for bk, bv in raw_boosts.items():
                            try:
                                fv = max(1.0, min(MAX_BOOST_FACTOR, float(bv)))
                                if fv > 1.005:
                                    norm_boosts[str(bk).strip().lower()] = round(fv, 2)
                            except Exception:
                                continue
                    CONFIG["app_boosts"] = norm_boosts
                    try:
                        ag = max(1.0, min(MAX_BOOST_FACTOR, float(CONFIG.get("active_boost_gain", 1.0))))
                    except Exception:
                        ag = 1.0
                    CONFIG["active_boost_gain"] = 1.0 if abs(ag - 1.0) < 0.005 else ag
                    shared_gain.set(CONFIG["active_boost_gain"])
                    get_profile()
        except Exception as e:
            print(f"Error loading config: {e}")
    else:
        needs_seed_save = True

    T.set_active_theme(CONFIG.get("ui_theme", T.DEFAULT_THEME_KEY))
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
        _emit_rebuild_menu()
    except Exception as e:
        print(f"Error saving config: {e}")


def flush_pending_save():
    global _config_save_timer
    with _SAVE_TIMER_LOCK:
        timer = _config_save_timer
        _config_save_timer = None
    if timer is not None:
        timer.cancel()
        save_config()


def save_config_debounced():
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


def set_run_on_startup(enable):
    key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
            if enable:
                executable_path = sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__)
                if not getattr(sys, "frozen", False):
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


# ---------------------------------------------------------------------------
# Tray Status & Live Cache Helpers
# ---------------------------------------------------------------------------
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
        if tooltip_changed:
            _last_tray_tooltip_text = text
        if state_changed:
            _tray_icon_state = new_state
    if (tooltip_changed or state_changed) and _bridge is not None:
        _bridge.tray_status_sig.emit(text, new_state)


def _get_tray_qicon(state: str = "idle"):
    if state not in _tray_qicon_cache:
        _tray_qicon_cache[state] = T.build_tray_qicon(state=state)
    return _tray_qicon_cache[state]


# ---------------------------------------------------------------------------
# SMTC, Mic Guard & Watchdog Backend (unchanged proven logic)
# ---------------------------------------------------------------------------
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
                if info and info.playback_status == 4:
                    playing_apps.add(app_id.lower())
    except Exception:
        _smtc_manager = None
        try:
            manager = await _get_smtc_manager(force_refresh=True)
            sessions = manager.get_sessions()
            for session in sessions:
                app_id = session.source_app_user_model_id
                if app_id:
                    info = session.get_playback_info()
                    if info and info.playback_status == 4:
                        playing_apps.add(app_id.lower())
        except Exception:
            _smtc_manager = None
    return playing_apps


async def _try_send_media_command(manager, command, target_app):
    sessions = manager.get_sessions()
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
    if force_refresh or not _mic_volume_cache or (now - _mic_cache_time) >= MIC_ENDPOINT_REFRESH_INTERVAL:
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


SESSION_ENUM_INTERVAL = 1.0
_WATCHDOG_SESSIONS_CACHE = []
_WATCHDOG_LAST_ENUM_TIME = 0.0
_WATCHDOG_SESSIONS_DIRTY = True


def _refresh_watchdog_sessions():
    """Enumerate CoreAudio sessions once per second and cache COM handles."""
    cached = []
    sessions = AudioUtilities.GetAllSessions()
    with LIVE_CACHE_LOCK:
        prev_cache = LIVE_SESSIONS_CACHE
    for session in sessions:
        try:
            if not session.Process:
                continue
            proc_name = session.Process.name().lower()
            ctl = session._ctl
            state = getattr(session, "State", None)
            if state is None and ctl is not None:
                state = ctl.GetState()
            if state == AudioSessionState.Expired.value or state == AudioSessionState.Expired:
                continue
            session_id = ""
            if ctl is not None:
                try:
                    session_id = str(ctl.GetSessionInstanceIdentifier() or "")
                except Exception:
                    session_id = ""
            meter = ctl.QueryInterface(IAudioMeterInformation) if ctl is not None else None
            vol_ctrl = session.SimpleAudioVolume
            prev_entry = prev_cache.get(proc_name)
            exe_path = prev_entry.get("exe_path", "") if isinstance(prev_entry, dict) else ""
            if not exe_path:
                try:
                    exe_path = session.Process.exe()
                except Exception:
                    exe_path = ""
            cached.append((proc_name, ctl, meter, vol_ctrl, exe_path, session_id))
        except Exception:
            continue
    return cached


def get_audio_state(smtc_playing_apps):
    global SEEN_PROCESSES, LIVE_SESSIONS_CACHE
    global _WATCHDOG_SESSIONS_CACHE, _WATCHDOG_LAST_ENUM_TIME, _WATCHDOG_SESSIONS_DIRTY

    now_mono = time.monotonic()
    if _WATCHDOG_SESSIONS_DIRTY or (now_mono - _WATCHDOG_LAST_ENUM_TIME) >= SESSION_ENUM_INTERVAL:
        _WATCHDOG_SESSIONS_CACHE = _refresh_watchdog_sessions()
        _WATCHDOG_LAST_ENUM_TIME = now_mono
        _WATCHDOG_SESSIONS_DIRTY = False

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

    gain = shared_gain.get()
    snoozed_now = get_snoozed_processes()
    paused_now = is_watchdog_paused()
    main_source_candidates = []

    for proc_name, ctl, meter, vol_ctrl, exe_path, session_id in _WATCHDOG_SESSIONS_CACHE:
        try:
            current_procs_this_frame.add(proc_name)

            state = ctl.GetState() if ctl is not None else None
            if state == AudioSessionState.Expired.value or state == AudioSessionState.Expired:
                _WATCHDOG_SESSIONS_DIRTY = True
                continue

            if proc_name != main_source:
                if state != AudioSessionState.Active.value and state != AudioSessionState.Active:
                    continue

            if (not paused_now) and proc_name not in SEEN_PROCESSES:
                try:
                    if vol_ctrl:
                        old_hw = float(vol_ctrl.GetMasterVolume())
                        old_logical = hw_to_logical(old_hw, gain)
                        if proc_name in pinned_vols:
                            target_start = max(0.0, min(MAX_BOOST_FACTOR, float(pinned_vols[proc_name])))
                            target_hw = logical_to_hw(target_start, gain)
                            vol_ctrl.SetMasterVolume(target_hw, None)
                            if abs(old_logical - target_start) > 0.01:
                                log_event(
                                    "AUTO_CAP",
                                    f"{proc_name}: {int(round(old_logical * 100))}% -> {int(round(target_start * 100))}% (pinned)",
                                )
                        elif proc_name not in ignored_procs:
                            if old_logical > default_cap:
                                vol_ctrl.SetMasterVolume(logical_to_hw(default_cap, gain), None)
                                if audio_worker is not None:
                                    audio_worker.request_boost_reapply()
                                log_event(
                                    "AUTO_CAP",
                                    f"{proc_name}: {int(round(old_logical * 100))}% -> {int(round(default_cap * 100))}% (default cap)",
                                )
                except Exception:
                    pass
                SEEN_PROCESSES.add(proc_name)

            peak = 0.0
            if meter is not None:
                try:
                    peak = max(0.0, min(1.0, float(meter.GetPeakValue())))
                except Exception:
                    peak = 0.0
                    _WATCHDOG_SESSIONS_DIRTY = True

            is_playing = False
            proc_no_exe = proc_name.replace(".exe", "")
            for smtc_app in smtc_playing_apps:
                if proc_no_exe in smtc_app:
                    is_playing = True
                    break
            if not is_playing:
                is_playing = peak > AUDIO_THRESHOLD

            existing = current_live_cache.get(proc_name)
            if existing is None:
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
                main_source_candidates.append((vol_ctrl, peak, is_playing, session_id))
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
            _WATCHDOG_SESSIONS_DIRTY = True

    target_volume_session_ids = []
    if main_source_candidates:
        playing_candidates = [c for c in main_source_candidates if c[1] > 0.0 or c[2]]
        if playing_candidates:
            best_vol_ctrl, best_peak, best_playing, best_sid = max(playing_candidates, key=lambda x: x[1])
            if best_vol_ctrl:
                # Put the active playing session first for reads...
                target_volume_ctrls.append(best_vol_ctrl)
                target_volume_session_ids.append(best_sid)
            if best_playing:
                target_is_playing = True
        # ...and include ALL other non-expired sessions so duplicate handles (e.g. Noctis) stay in sync!
        for vc, peak, playing, sid in main_source_candidates:
            if vc and vc not in target_volume_ctrls:
                target_volume_ctrls.append(vc)
                target_volume_session_ids.append(sid)
        target_proc_name = main_source

    SEEN_PROCESSES = SEEN_PROCESSES.intersection(current_procs_this_frame)

    with LIVE_CACHE_LOCK:
        LIVE_SESSIONS_CACHE = current_live_cache

    return (
        pause_active,
        duck_active,
        target_lowest_vol,
        target_volume_ctrls,
        target_volume_session_ids,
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
    manual_override_duck = False
    seen_main_session_ids = set()
    last_pause_audio_time = 0.0
    last_duck_audio_time = 0.0
    active_pause_trigger = ""
    active_duck_trigger = ""

    active_base_volume = user_normal_volume
    current_volume = user_normal_volume
    last_applied_volume = None
    last_applied_gain = shared_gain.get()

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    smtc_apps = set()
    last_smtc_poll = 0.0
    last_mic_check = 0.0

    try:
        while running:
            try:
                now = time.monotonic()

                if is_mic_guard_enabled() and (now - last_mic_check) >= MIC_GUARD_INTERVAL:
                    check_and_restore_mic_volumes()
                    last_mic_check = now

                if (now - last_smtc_poll) >= SMTC_POLL_INTERVAL:
                    smtc_apps = loop.run_until_complete(get_smtc_playing_apps())
                    last_smtc_poll = now

                (
                    pause_active_now,
                    duck_active_now,
                    target_duck_vol,
                    target_volume_ctrls,
                    target_volume_session_ids,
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
                    main_boost_cap = max(1.0, float(CONFIG.get("app_boosts", {}).get(main_source_name, 1.0)))
                gain = shared_gain.get()
                boost_transitioning = shared_gain.is_transitioning()
                gain_changed = abs(gain - last_applied_gain) > 0.004
                main_no_exe = main_source_name.replace(".exe", "")
                main_smtc_playing = any(main_no_exe in app for app in smtc_apps)
                main_is_actually_playing = target_is_playing or main_smtc_playing
                in_manual_grace = (now - _get_last_manual_main_adjust_time()) < MANUAL_MAIN_GRACE_SECONDS

                wd_paused_mode = is_watchdog_paused()
                snoozed_now = get_snoozed_processes()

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
                        if target_volume_ctrls and not boost_transitioning:
                            hw_write = logical_to_hw(current_volume, gain)
                            for ctrl in target_volume_ctrls:
                                try:
                                    ctrl.SetMasterVolume(hw_write, None)
                                except Exception:
                                    pass
                            last_applied_volume = current_volume
                            last_applied_gain = gain
                            if audio_worker is not None:
                                audio_worker.notify_external_app_volume(main_source_name, current_volume)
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

                if active_pause_trigger and active_pause_trigger in snoozed_now:
                    last_pause_audio_time = 0.0
                    active_pause_trigger = ""
                if active_duck_trigger and active_duck_trigger in snoozed_now:
                    last_duck_audio_time = 0.0
                    active_duck_trigger = ""

                if pause_active_now:
                    last_pause_audio_time = now
                    current_pause_state = True
                    if pause_trigger_proc:
                        active_pause_trigger = pause_trigger_proc
                else:
                    current_pause_state = (now - last_pause_audio_time) < grace_period

                if duck_active_now:
                    last_duck_audio_time = now
                    current_duck_state = True
                    if duck_trigger_proc:
                        active_duck_trigger = duck_trigger_proc
                else:
                    current_duck_state = (now - last_duck_audio_time) < grace_period

                # If a duplicate CoreAudio session appears for the already-running main app,
                # sync it to the current watchdog volume instead of letting Windows' default 100%
                # overwrite user_normal_volume / saved_main_volume.
                current_main_sids = {sid for sid in target_volume_session_ids if sid}
                if seen_main_session_ids and current_main_sids and not boost_transitioning and not in_manual_grace:
                    new_sids = current_main_sids - seen_main_session_ids
                    if new_sids:
                        sync_vol = current_volume if (is_ducking or current_duck_state) else user_normal_volume
                        sync_hw = logical_to_hw(sync_vol, gain)
                        for ctrl, sid in zip(target_volume_ctrls, target_volume_session_ids):
                            if sid in new_sids:
                                try:
                                    ctrl.SetMasterVolume(sync_hw, None)
                                except Exception:
                                    pass
                seen_main_session_ids = current_main_sids

                if not current_duck_state and not current_pause_state and not is_paused and not is_ducking:
                    if target_volume_ctrls and not boost_transitioning:
                        try:
                            if gain_changed:
                                last_applied_gain = gain
                                active_base_volume = user_normal_volume
                                current_volume = user_normal_volume
                                last_applied_volume = user_normal_volume
                            else:
                                actual_hw = float(target_volume_ctrls[0].GetMasterVolume())
                                actual_vol = hw_to_logical(actual_hw, gain)
                                if actual_vol > 0.01:
                                    if gain > 1.005 and main_boost_cap > 1.005 and actual_hw >= 0.99 and user_normal_volume > gain:
                                        # Preserve desired logical volume when headroom-limited
                                        pass
                                    elif abs(actual_vol - user_normal_volume) > 0.01:
                                        user_normal_volume = min(main_boost_cap, actual_vol)
                                        with CONFIG_LOCK:
                                            get_profile()["saved_main_volume"] = user_normal_volume
                                        save_config_debounced()
                                    active_base_volume = user_normal_volume
                                    current_volume = user_normal_volume
                                    last_applied_volume = user_normal_volume
                                    last_applied_gain = gain
                        except Exception:
                            pass

                if current_pause_state and not is_paused:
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

                if current_duck_state and not is_ducking:
                    is_ducking = True
                    manual_override_duck = False
                    active_base_volume = user_normal_volume
                    current_volume = active_base_volume
                    last_applied_volume = active_base_volume
                    log_event(
                        "DUCK_START",
                        f"Trigger: {active_duck_trigger or 'unknown'} (peak {duck_trigger_peak:.2f}) -> target {int(round(target_duck_vol * 100))}%",
                    )

                if boost_transitioning:
                    # Do not read/write main_source while boost transition mute is active
                    last_applied_gain = gain
                elif in_manual_grace:
                    if target_volume_ctrls:
                        try:
                            actual_hw = float(target_volume_ctrls[0].GetMasterVolume())
                            actual_vol = hw_to_logical(actual_hw, gain)
                            if actual_vol > 0.01:
                                new_base = min(main_boost_cap, actual_vol)
                                user_normal_volume = new_base
                                active_base_volume = new_base
                                with CONFIG_LOCK:
                                    get_profile()["saved_main_volume"] = new_base
                                save_config_debounced()
                            if is_ducking or current_duck_state:
                                manual_override_duck = True
                            current_volume = actual_vol
                            last_applied_volume = actual_vol
                            last_applied_gain = gain
                        except Exception:
                            pass
                else:
                    if target_volume_ctrls and (is_ducking or current_duck_state):
                        if last_applied_volume is not None and not gain_changed:
                            try:
                                actual_hw = float(target_volume_ctrls[0].GetMasterVolume())
                                actual_vol = hw_to_logical(actual_hw, gain)
                                if abs(actual_vol - last_applied_volume) > 0.04:
                                    if actual_vol > 0.01:
                                        new_base = min(main_boost_cap, actual_vol)
                                        active_base_volume = new_base
                                        user_normal_volume = new_base
                                        with CONFIG_LOCK:
                                            get_profile()["saved_main_volume"] = new_base
                                        save_config_debounced()
                                    if current_duck_state:
                                        manual_override_duck = True
                                    current_volume = actual_vol
                                    last_applied_volume = actual_vol
                            except Exception:
                                pass

                    if not current_duck_state:
                        manual_override_duck = False

                    if manual_override_duck and current_duck_state:
                        target_vol = active_base_volume
                    else:
                        target_vol = (active_base_volume * target_duck_vol) if current_duck_state else active_base_volume
                    factor = 0.05 + (fade_speed * 0.95)
                    if abs(current_volume - target_vol) > 0.01:
                        current_volume += (target_vol - current_volume) * factor
                    else:
                        current_volume = target_vol

                    if target_volume_ctrls and (is_ducking or current_duck_state):
                        hw_write = logical_to_hw(current_volume, gain)
                        for ctrl in target_volume_ctrls:
                            try:
                                ctrl.SetMasterVolume(hw_write, None)
                            except Exception:
                                pass
                        last_applied_volume = current_volume
                        last_applied_gain = gain
                        if audio_worker is not None:
                            audio_worker.notify_external_app_volume(main_source_name, current_volume)

                        if not current_duck_state and abs(current_volume - active_base_volume) <= 0.01:
                            is_ducking = False
                            manual_override_duck = False
                            current_volume = active_base_volume
                            base_hw = logical_to_hw(active_base_volume, gain)
                            for ctrl in target_volume_ctrls:
                                try:
                                    ctrl.SetMasterVolume(base_hw, None)
                                except Exception:
                                    pass
                            last_applied_volume = active_base_volume
                            last_applied_gain = gain
                            if audio_worker is not None:
                                audio_worker.notify_external_app_volume(main_source_name, active_base_volume)
                            log_event(
                                "DUCK_END",
                                f"Trigger: {active_duck_trigger or 'unknown'} cleared -> restored {main_source_name} to {int(round(active_base_volume * 100))}%",
                            )
                            active_duck_trigger = ""

                _set_active_triggers(
                    active_pause_trigger if current_pause_state else "",
                    active_duck_trigger if current_duck_state else "",
                )
                if current_pause_state:
                    update_tray_status(f"Paused {main_no_exe}")
                elif current_duck_state:
                    update_tray_status(f"Ducking {main_no_exe} at {int(target_duck_vol * 100)}%")
                else:
                    update_tray_status("Idle")

            except Exception:
                pass
            time.sleep(0.1)
    finally:
        loop.close()
        comtypes.CoUninitialize()


# ---------------------------------------------------------------------------
# Qt Main Thread UI & System Tray
# ---------------------------------------------------------------------------
def _apply_theme_everywhere(theme_key: str):
    T.set_active_theme(theme_key)
    if mixer_flyout is not None:
        mixer_flyout.apply_theme()
    if settings_window is not None:
        settings_window.apply_theme()
    _emit_rebuild_menu()


def _rebuild_tray_menu_qt():
    global tray_menu
    if tray_icon is None:
        return
    old_menu = tray_menu
    new_menu = QMenu()
    new_menu.setStyleSheet(T.build_qss(T.get_theme()))
    tray_menu = new_menu

    with CONFIG_LOCK:
        profiles = list(CONFIG.get("profiles", {}).keys())
        curr_prof = CONFIG.get("current_profile", "Default")
        flyout_hk = (CONFIG.get("hotkeys", {}).get("toggle_flyout") or "").strip()
        cur_theme = T.normalize_theme_key(CONFIG.get("ui_theme"))
        cur_layout = T.normalize_layout_key(CONFIG.get("flyout_layout"))

    mixer_label = f"Quick Mixer ({flyout_hk})" if flyout_hk else "Quick Mixer"
    act_mixer = QAction(mixer_label, tray_menu)
    f = act_mixer.font()
    f.setBold(True)
    act_mixer.setFont(f)
    act_mixer.triggered.connect(_toggle_flyout_slot)
    tray_menu.addAction(act_mixer)

    act_settings = QAction("Settings", tray_menu)
    act_settings.triggered.connect(_open_settings_slot)
    tray_menu.addAction(act_settings)

    tray_menu.addSeparator()

    act_pause = QAction("Pause Watchdog", tray_menu)
    act_pause.setCheckable(True)
    act_pause.setChecked(is_watchdog_paused())
    act_pause.triggered.connect(lambda: toggle_watchdog_paused(source="tray"))
    tray_menu.addAction(act_pause)

    active_trigger, snoozed = get_snooze_state()
    if active_trigger:
        snooze_label = f"Snooze {format_app_name(active_trigger)}"
    elif snoozed:
        snooze_label = f"Clear Snooze ({len(snoozed)})"
    else:
        snooze_label = "Snooze Active Trigger"
    act_snooze = QAction(snooze_label, tray_menu)
    act_snooze.setEnabled(bool(active_trigger or snoozed))
    act_snooze.triggered.connect(lambda: snooze_or_clear_active_trigger(source="tray"))
    tray_menu.addAction(act_snooze)

    tray_menu.addSeparator()

    # Profiles submenu
    prof_menu = tray_menu.addMenu("Profiles")
    prof_menu.setStyleSheet(T.build_qss(T.get_theme()))
    prof_group = QActionGroup(prof_menu)
    prof_group.setExclusive(True)
    for p_name in profiles:
        pa = QAction(p_name, prof_menu)
        pa.setCheckable(True)
        pa.setChecked(p_name == curr_prof)
        pa.triggered.connect(lambda _=False, n=p_name: _select_profile_from_tray(n))
        prof_group.addAction(pa)
        prof_menu.addAction(pa)

    # Theme quick-switch submenu
    th_menu = tray_menu.addMenu("Theme")
    th_menu.setStyleSheet(T.build_qss(T.get_theme()))
    th_group = QActionGroup(th_menu)
    th_group.setExclusive(True)
    for tk in T.THEME_ORDER:
        ta = QAction(T.get_theme(tk).name, th_menu)
        ta.setCheckable(True)
        ta.setChecked(tk == cur_theme)
        ta.triggered.connect(lambda _=False, k=tk: _select_theme_from_tray(k))
        th_group.addAction(ta)
        th_menu.addAction(ta)

    # Quick layout toggle
    lo_label = "Use Compact Card" if cur_layout == "drawer" else "Use Side Drawer"
    act_lo = QAction(lo_label, tray_menu)
    act_lo.triggered.connect(lambda: _select_layout_from_tray("compact" if cur_layout == "drawer" else "drawer"))
    tray_menu.addAction(act_lo)

    tray_menu.addSeparator()

    act_exit = QAction("Exit", tray_menu)
    act_exit.triggered.connect(_exit_app)
    tray_menu.addAction(act_exit)

    tray_icon.setContextMenu(tray_menu)
    if old_menu is not None and old_menu is not tray_menu:
        old_menu.deleteLater()


def _select_profile_from_tray(name: str):
    with CONFIG_LOCK:
        if name not in CONFIG.get("profiles", {}):
            return
        CONFIG["current_profile"] = name
    save_config()
    if settings_window is not None:
        settings_window.refresh_all()
    if mixer_flyout is not None and mixer_flyout.is_flyout_visible():
        mixer_flyout.refresh_sessions()


def _select_theme_from_tray(key: str):
    with CONFIG_LOCK:
        CONFIG["ui_theme"] = T.normalize_theme_key(key)
    save_config()
    _apply_theme_everywhere(key)


def _select_layout_from_tray(mode: str):
    mode = T.normalize_layout_key(mode)
    with CONFIG_LOCK:
        CONFIG["flyout_layout"] = mode
    save_config()
    if mixer_flyout is not None:
        mixer_flyout.set_layout_mode(mode, persist=False)
    if settings_window is not None:
        settings_window.refresh_appearance_tab()


def _toggle_flyout_slot():
    if mixer_flyout is None:
        return
    if mixer_flyout.is_flyout_visible():
        mixer_flyout.hide_flyout()
    else:
        mixer_flyout.show_flyout()


def _open_settings_slot():
    if settings_window is not None:
        settings_window.show_window()


def _on_tray_activated(reason: QSystemTrayIcon.ActivationReason):
    if reason == QSystemTrayIcon.ActivationReason.Trigger:
        if mixer_flyout is not None and mixer_flyout.was_just_hidden(0.25):
            return
        _toggle_flyout_slot()
    elif reason == QSystemTrayIcon.ActivationReason.MiddleClick:
        toggle_watchdog_paused(source="tray")


def _on_tray_status_qt(text: str, state: str):
    if tray_icon is None:
        return
    tray_icon.setToolTip(f"Audio Watchdog — {text}")
    tray_icon.setIcon(_get_tray_qicon(state))


def _on_controls_changed_qt():
    if mixer_flyout is not None:
        mixer_flyout.update_control_buttons(force=True)
    if settings_window is not None:
        settings_window.update_control_buttons(force=True)


def _on_hotkey_status_qt():
    if settings_window is not None:
        settings_window.refresh_hotkeys_tab()


def _on_settings_refresh_qt():
    if settings_window is not None:
        settings_window.refresh_all()


def _on_flyout_refresh_qt():
    if mixer_flyout is not None and mixer_flyout.is_flyout_visible():
        mixer_flyout.refresh_sessions()


def _on_active_gain_changed(new_gain: float):
    with CONFIG_LOCK:
        CONFIG["active_boost_gain"] = 1.0 if abs(new_gain - 1.0) < 0.005 else round(float(new_gain), 4)
    save_config_debounced()


def _on_duck_volume_changed_from_flyout(val: float):
    if settings_window is not None:
        settings_window.sync_duck_volume(val)


def _exit_app():
    global running
    running = False
    if audio_worker is not None:
        audio_worker.stop(restore_boost=True, timeout=1.5)
    flush_pending_save()
    if mixer_flyout is not None:
        mixer_flyout.hide_flyout(immediate=True)
    if settings_window is not None:
        settings_window.hide_window()
    if tray_icon is not None:
        tray_icon.hide()
    if _qt_app is not None:
        _qt_app.quit()


def main():
    global _qt_app, _bridge, tray_icon, audio_worker, mixer_flyout, settings_window, hotkey_manager

    # Ensure crisp DPI awareness and consistent rendering before QApplication starts
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
    load_config()
    set_run_on_startup(CONFIG.get("run_on_startup", False))

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("Audio Watchdog")
    _qt_app = app

    _bridge = AppBridge()
    _bridge.tray_status_sig.connect(_on_tray_status_qt, Qt.ConnectionType.QueuedConnection)
    _bridge.rebuild_menu_sig.connect(_rebuild_tray_menu_qt, Qt.ConnectionType.QueuedConnection)
    _bridge.toggle_flyout_sig.connect(_toggle_flyout_slot, Qt.ConnectionType.QueuedConnection)
    _bridge.open_settings_sig.connect(_open_settings_slot, Qt.ConnectionType.QueuedConnection)
    _bridge.hotkey_status_sig.connect(_on_hotkey_status_qt, Qt.ConnectionType.QueuedConnection)
    _bridge.controls_changed_sig.connect(_on_controls_changed_qt, Qt.ConnectionType.QueuedConnection)
    _bridge.settings_refresh_sig.connect(_on_settings_refresh_qt, Qt.ConnectionType.QueuedConnection)
    _bridge.flyout_refresh_sig.connect(_on_flyout_refresh_qt, Qt.ConnectionType.QueuedConnection)

    # Background COM audio worker (keeps Quick Mixer 100% stall-free)
    audio_worker = AudioBridgeWorker(
        config_ref=CONFIG,
        config_lock=CONFIG_LOCK,
        on_manual_main_adjust_fn=notify_manual_main_adjust,
        shared_gain=shared_gain,
        on_active_gain_changed_fn=_on_active_gain_changed,
        log_event_fn=log_event,
    )
    audio_worker.start()

    # Quick Mixer Flyout
    mixer_flyout = QuickMixerFlyout(
        worker=audio_worker,
        config_ref=CONFIG,
        config_lock=CONFIG_LOCK,
        save_config_fn=save_config_debounced,
        open_settings_fn=_open_settings_slot,
        get_status_fn=get_tray_status_text,
        get_live_fn=_get_live_snapshot,
        log_event_fn=log_event,
        on_role_changed_fn=_emit_settings_refresh,
        on_layout_changed_fn=lambda _m: (settings_window.refresh_appearance_tab() if settings_window else None, _emit_rebuild_menu()),
        on_duck_volume_changed_fn=_on_duck_volume_changed_from_flyout,
        audio_threshold=AUDIO_THRESHOLD,
        is_watchdog_paused_fn=is_watchdog_paused,
        on_toggle_watchdog_pause_fn=toggle_watchdog_paused,
        get_snooze_state_fn=get_snooze_state,
        on_snooze_trigger_fn=snooze_or_clear_active_trigger,
    )

    # Settings Window (pre-instantiated hidden -> instant open!)
    settings_window = SettingsWindow(
        config_ref=CONFIG,
        config_lock=CONFIG_LOCK,
        default_profile=DEFAULT_PROFILE,
        default_hotkeys=DEFAULT_HOTKEYS,
        default_ignored=DEFAULT_IGNORED_PROCESSES,
        save_config_fn=save_config_debounced,
        save_config_immediate_fn=save_config,
        flush_pending_save_fn=flush_pending_save,
        set_startup_fn=set_run_on_startup,
        get_status_fn=get_tray_status_text,
        get_live_snapshot_fn=_get_live_snapshot,
        get_event_log_fn=get_event_log_entries,
        clear_event_log_fn=clear_event_log,
        log_event_fn=log_event,
        is_watchdog_paused_fn=is_watchdog_paused,
        toggle_watchdog_paused_fn=toggle_watchdog_paused,
        is_mic_guard_enabled_fn=is_mic_guard_enabled,
        toggle_mic_guard_fn=toggle_mic_guard,
        get_snooze_state_fn=get_snooze_state,
        snooze_or_clear_fn=snooze_or_clear_active_trigger,
        get_hotkey_errors_fn=get_hotkey_errors,
        reload_hotkeys_fn=reload_global_hotkeys,
        toggle_flyout_fn=_toggle_flyout_slot,
        notify_flyout_refresh_fn=_emit_flyout_refresh,
    )
    settings_window.theme_changed.connect(_apply_theme_everywhere)
    settings_window.layout_mode_changed.connect(
        lambda mode: (mixer_flyout.set_layout_mode(mode, persist=False), _emit_rebuild_menu())
    )
    audio_worker.icon_ready.connect(settings_window.on_icon_ready)

    # Native Qt System Tray Icon
    tray_icon = QSystemTrayIcon(_get_tray_qicon("idle"), app)
    tray_icon.setToolTip("Audio Watchdog — Idle")
    tray_icon.activated.connect(_on_tray_activated)
    _rebuild_tray_menu_qt()
    tray_icon.show()

    # Global Hotkeys (signals queued safely into Qt loop)
    with CONFIG_LOCK:
        initial_hotkeys = dict(CONFIG.get("hotkeys", DEFAULT_HOTKEYS))

    hotkey_manager = GlobalHotkeyManager(
        callbacks={
            "toggle_flyout": lambda: _bridge.toggle_flyout_sig.emit(),
            "toggle_watchdog_pause": lambda: toggle_watchdog_paused(source="hotkey"),
            "snooze_active_trigger": lambda: snooze_or_clear_active_trigger(source="hotkey"),
            "toggle_mic_guard": lambda: toggle_mic_guard(source="hotkey"),
        },
        initial_hotkeys=initial_hotkeys,
        on_status_change=_on_hotkey_status_change,
    )
    hotkey_manager.start()

    # Background Audio Watchdog loop
    t_watchdog = threading.Thread(target=watchdog_loop, name="WatchdogLoop", daemon=True)
    t_watchdog.start()

    exit_code = app.exec()
    _exit_app()
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
