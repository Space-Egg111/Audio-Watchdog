"""Background COM audio worker thread for zero-stall Quick Mixer UI."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import math
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

import comtypes
from PIL import Image
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage
from pycaw.constants import AudioSessionState, EDataFlow, ERole
from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume, IAudioMeterInformation


# ---------------------------------------------------------------------------
# Win32 Icon Extraction -> Thread-safe QImage
# ---------------------------------------------------------------------------
SHGFI_ICON = 0x000000100
SHGFI_LARGEICON = 0x000000000
SHGFI_SYSICONINDEX = 0x000004000
SHIL_EXTRALARGE = 0x2
BI_RGB = 0
DIB_RGB_COLORS = 0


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


_QIMAGE_CACHE_LOCK = threading.Lock()
_QIMAGE_CACHE: Dict[str, Optional[QImage]] = {}


def _hicon_to_pil(hicon: int, size: int = 48) -> Optional[Image.Image]:
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    ii = ICONINFO()
    if not user32.GetIconInfo(hicon, ctypes.byref(ii)):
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
        bmi.biHeight = -h
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = BI_RGB

        buf = ctypes.create_string_buffer(w * h * 4)
        hdc = user32.GetDC(None)
        gdi32.GetDIBits(hdc, ii.hbmColor, 0, h, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
        user32.ReleaseDC(None, hdc)

        img = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).copy()

        # Handle legacy icons without alpha channel via mask bitmap
        if img.getextrema()[3][1] == 0 and ii.hbmMask:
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


def extract_exe_qimage(exe_path: str, size: int = 48) -> Optional[QImage]:
    """Extract an executable icon as a thread-safe QImage (cached)."""
    if not exe_path:
        return None
    cache_key = f"{exe_path.lower()}:{size}"
    with _QIMAGE_CACHE_LOCK:
        if cache_key in _QIMAGE_CACHE:
            return _QIMAGE_CACHE[cache_key]

    qimg: Optional[QImage] = None
    hicon = None
    try:
        shfi = SHFILEINFOW()
        res = ctypes.windll.shell32.SHGetFileInfoW(
            exe_path,
            0,
            ctypes.byref(shfi),
            ctypes.sizeof(shfi),
            SHGFI_ICON | SHGFI_LARGEICON,
        )
        if res and shfi.hIcon:
            hicon = shfi.hIcon
            pil = _hicon_to_pil(hicon, size=size)
            if pil is not None:
                raw = pil.tobytes("raw", "RGBA")
                qimg = QImage(raw, pil.width, pil.height, pil.width * 4, QImage.Format.Format_RGBA8888).copy()
    except Exception:
        qimg = None
    finally:
        if hicon:
            try:
                ctypes.windll.user32.DestroyIcon(hicon)
            except Exception:
                pass

    with _QIMAGE_CACHE_LOCK:
        _QIMAGE_CACHE[cache_key] = qimg
    return qimg


def get_cached_exe_qimage(exe_path: str, size: int = 48) -> Optional[QImage]:
    if not exe_path:
        return None
    with _QIMAGE_CACHE_LOCK:
        return _QIMAGE_CACHE.get(f"{exe_path.lower()}:{size}")


def format_app_name(proc_name: str) -> str:
    base = proc_name.rsplit(".", 1)[0]
    if not base:
        return proc_name
    return base[0].upper() + base[1:]


# ---------------------------------------------------------------------------
# COM Helpers (call ONLY from COM-initialized threads)
# ---------------------------------------------------------------------------
def _get_default_playback_id(enumerator=None) -> Optional[str]:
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
    """Return (vol_iface, meter_iface, device_name, device_id)."""
    try:
        speakers = AudioUtilities.GetSpeakers()
        if not speakers:
            return None, None, "Master Output", None

        name = getattr(speakers, "FriendlyName", None) or "Master Output"
        dev_id = getattr(speakers, "id", None)
        dev = getattr(speakers, "_dev", speakers)

        vol_iface = getattr(speakers, "EndpointVolume", None)
        if vol_iface is None:
            interface = dev.Activate(
                IAudioEndpointVolume._iid_,
                comtypes.CLSCTX_INPROC_SERVER,
                None,
            )
            vol_iface = interface.QueryInterface(IAudioEndpointVolume)

        meter_iface = None
        try:
            m_iface = dev.Activate(
                IAudioMeterInformation._iid_,
                comtypes.CLSCTX_INPROC_SERVER,
                None,
            )
            meter_iface = m_iface.QueryInterface(IAudioMeterInformation)
        except Exception:
            meter_iface = None

        return vol_iface, meter_iface, name, dev_id
    except Exception:
        return None, None, "Master Output", None


def _select_active_session_ctrl(entry: dict):
    """Return the active/highest-peak (ctrl, state) for a grouped process entry."""
    pairs = entry.get("pairs") or []
    best_ctrl = None
    best_score = (-1, -1.0)
    for ctrl, meter, _state in pairs:
        if ctrl is None:
            continue
        peak = 0.0
        if meter is not None:
            try:
                peak = float(meter.GetPeakValue())
            except Exception:
                peak = 0.0
        state = _state
        try:
            # Prefer actively playing (peak > 0.002), then Active state (1), then highest peak
            score = (2 if peak > 0.002 else (1 if (state == AudioSessionState.Active.value or state == AudioSessionState.Active) else 0), peak)
        except Exception:
            score = (0, peak)
        if score > best_score:
            best_score = score
            best_ctrl = ctrl
    if best_ctrl is not None:
        return best_ctrl
    ctrls = entry.get("ctrls") or []
    return ctrls[0] if ctrls else None


def _enumerate_grouped_sessions():
    """Return dict proc_name -> {proc_name, exe_path, display_name, volume, muted, ctrls, meters, pairs}."""
    always_hidden = {"audiodg.exe", "system", "idle"}
    grouped: Dict[str, dict] = {}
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

                ctrl = session.SimpleAudioVolume
                meter = None
                try:
                    meter = session._ctl.QueryInterface(IAudioMeterInformation)
                except Exception:
                    meter = None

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
                        "meters": [meter] if meter is not None else [],
                        "pairs": [(ctrl, meter, state)],
                    }
                else:
                    grouped[proc_name]["ctrls"].append(ctrl)
                    if meter is not None:
                        grouped[proc_name]["meters"].append(meter)
                    grouped[proc_name]["pairs"].append((ctrl, meter, state))
            except Exception:
                continue

        # Ensure initial volume/mute reflect the active/playing session rather than an idle duplicate
        for entry in grouped.values():
            active_ctrl = _select_active_session_ctrl(entry)
            if active_ctrl is not None:
                try:
                    entry["volume"] = float(active_ctrl.GetMasterVolume())
                    entry["muted"] = bool(active_ctrl.GetMute())
                except Exception:
                    pass
    except Exception:
        pass
    return grouped


# ---------------------------------------------------------------------------
# Smart Headroom Boost Constants & Pure Helpers
# ---------------------------------------------------------------------------
MAX_BOOST_FACTOR = 3.0
BOOST_PRESETS = (1.0, 1.5, 2.0, 2.5, 3.0)
GAIN_TRANSITION_MUTE_SECS = 0.55
GAIN_TRANSITION_SETTLE_SECS = 0.15


def logical_to_hw(logical_vol: float, gain: float) -> float:
    """Convert an APP logical volume (0.0..MAX_BOOST_FACTOR) to CoreAudio scalar (0.0..1.0)."""
    g = max(1.0, float(gain))
    return max(0.0, min(1.0, float(logical_vol) / g))


def hw_to_logical(hw_vol: float, gain: float) -> float:
    """Convert an APP CoreAudio scalar (0.0..1.0) back to logical volume under active gain."""
    g = max(1.0, float(gain))
    return max(0.0, float(hw_vol) * g)


def master_logical_to_hw(logical_master: float, gain: float) -> float:
    """Convert base user MASTER volume (0.0..1.0) to hardware endpoint scalar (0.0..1.0)."""
    g = max(1.0, float(gain))
    return max(0.0, min(1.0, float(logical_master) * g))


def master_hw_to_logical(hw_master: float, gain: float) -> float:
    """Convert hardware endpoint MASTER scalar (0.0..1.0) back to base user master volume."""
    g = max(1.0, float(gain))
    return max(0.0, min(1.0, float(hw_master) / g))


def gain_to_db(gain: float) -> float:
    """Convert linear amplitude ratio (e.g. 2.0) to decibels (+6.02 dB)."""
    return 20.0 * math.log10(max(1e-6, float(gain)))


def db_to_gain(db: float) -> float:
    """Convert decibels (e.g. +6.02 dB) to linear amplitude ratio (2.0)."""
    return 10.0 ** (float(db) / 20.0)


def _scalar_to_db_anchored(scalar: float, s0: float, db0: float, min_db: float, max_db: float) -> float:
    """Smooth monotonic scalar->dB mapping anchored at the endpoint's real (s0, db0) operating point."""
    s = max(0.0, min(1.0, float(scalar)))
    if s <= 0.001:
        return min_db
    if s >= 0.999:
        return max_db
    if abs(s - s0) < 1e-4:
        return db0
    if 0.01 < s0 < 0.99 and min_db < db0 < max_db:
        if s > s0:
            t = (s - s0) / (1.0 - s0)
            return db0 + t * (max_db - db0)
        t = s / s0
        return min_db + t * (db0 - min_db)
    # Fallback standard perceptual curve
    return max(min_db, min(max_db, 34.0 * math.log10(s)))


def _db_to_scalar_anchored(db: float, s0: float, db0: float, min_db: float, max_db: float) -> float:
    """Inverse of _scalar_to_db_anchored for keeping the UI Master slider consistent."""
    d = max(min_db, min(max_db, float(db)))
    if d <= min_db + 0.01:
        return 0.0
    if d >= max_db - 0.01:
        return 1.0
    if abs(d - db0) < 0.01:
        return s0
    if 0.01 < s0 < 0.99 and min_db < db0 < max_db:
        if d > db0:
            t = (d - db0) / (max_db - db0)
            return max(0.0, min(1.0, s0 + t * (1.0 - s0)))
        t = (d - min_db) / (db0 - min_db)
        return max(0.0, min(1.0, t * s0))
    return max(0.0, min(1.0, 10.0 ** (d / 34.0)))


def format_boost_label(factor: float) -> str:
    """Return compact label like '1.5×', '2×', '2.5×', '3×'."""
    f = round(float(factor), 2)
    if abs(f - round(f)) < 0.01:
        return f"{int(round(f))}×"
    return f"{f:.1f}×"


def next_boost_preset(current: float) -> float:
    """Cycle Off (1.0) -> 1.5 -> 2.0 -> 2.5 -> 3.0 -> Off (1.0)."""
    cur = float(current)
    for preset in BOOST_PRESETS:
        if preset > cur + 0.05:
            return preset
    return 1.0


class SharedGainState:
    """Thread-safe active boost gain & transition guard shared between AudioBridgeWorker and WatchdogLoop."""

    def __init__(self, initial_gain: float = 1.0):
        self._lock = threading.Lock()
        self._gain = max(1.0, min(MAX_BOOST_FACTOR + 1.0, float(initial_gain)))
        self._transitioning = False

    def get(self) -> float:
        with self._lock:
            return self._gain

    def set(self, gain: float) -> None:
        g = max(1.0, min(MAX_BOOST_FACTOR + 1.0, float(gain)))
        if abs(g - 1.0) < 0.005:
            g = 1.0
        with self._lock:
            self._gain = g

    def set_transitioning(self, active: bool) -> None:
        with self._lock:
            self._transitioning = bool(active)

    def is_transitioning(self) -> bool:
        with self._lock:
            return self._transitioning


# ---------------------------------------------------------------------------
# Off-UI-Thread Audio Bridge Worker
# ---------------------------------------------------------------------------
class AudioBridgeWorker(QObject):
    """Handles all CoreAudio COM enumeration, peak polling, boost gain-staging, and writes off the UI thread."""

    sessions_ready = Signal(dict, list)       # (master_dict, sessions_list)
    peaks_ready = Signal(dict, float)         # ({proc_name: float}, master_peak)
    master_changed = Signal(float, bool)      # (logical_vol, muted)
    app_state_changed = Signal(str, float, bool)  # (proc_name, logical_vol, muted)
    icon_ready = Signal(str, object)          # (exe_path, QImage)
    boost_state_changed = Signal(float, float)  # (active_gain, hw_master_vol)

    PEAK_INTERVAL = 0.033       # ~30 Hz real peak polling while flyout is open
    FULL_REFRESH_INTERVAL = 1.4 # Full session enumeration while flyout is open
    VOL_SYNC_INTERVAL = 0.25    # Poll external volume/mute edits while flyout is open
    LOCAL_WRITE_GRACE = 0.35    # Ignore read-back jitter right after user drags slider

    def __init__(
        self,
        config_ref: dict,
        config_lock: threading.RLock,
        on_manual_main_adjust_fn: Optional[Callable[[], None]] = None,
        shared_gain: Optional[SharedGainState] = None,
        on_active_gain_changed_fn: Optional[Callable[[float], None]] = None,
        log_event_fn: Optional[Callable[[str, str], None]] = None,
    ):
        super().__init__()
        self.config_ref = config_ref
        self.config_lock = config_lock
        self.on_manual_main_adjust_fn = on_manual_main_adjust_fn
        self.shared_gain = shared_gain if shared_gain is not None else SharedGainState(1.0)
        self.on_active_gain_changed_fn = on_active_gain_changed_fn
        self.log_event_fn = log_event_fn

        self._running = False
        self._active = False  # True while Quick Mixer flyout is visible
        self._restore_on_exit = False
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None

        self._force_refresh = True
        self._boost_dirty = True
        self._pending_master_vol: Optional[float] = None
        self._pending_master_mute: Optional[bool] = None
        self._pending_app_vols: Dict[str, float] = {}
        self._pending_app_mutes: Dict[str, bool] = {}
        self._pending_boost_changes: Dict[str, float] = {}  # proc -> desired boost cap (1.0 removes)
        self._recent_writes: Dict[str, float] = {}
        self._recent_master_write = 0.0

        # Snapshot readable immediately on UI Frame 0 without locking COM
        self._snap_lock = threading.Lock()
        self._snap_master = {
            "name": "Master Output",
            "id": None,
            "volume": 1.0,
            "hw_volume": 1.0,
            "boost_gain": 1.0,
            "muted": False,
        }
        self._snap_sessions: List[dict] = []

        # Worker-thread-only COM state
        self._enumerator = None
        self._master_ctrl = None
        self._master_meter = None
        self._master_name = "Master Output"
        self._master_id = None
        self._master_vol = 1.0          # actual hardware endpoint scalar (0..1)
        self._master_db = 0.0           # actual hardware endpoint level in dB
        self._min_db = -96.0
        self._max_db = 0.0
        self._logical_master_vol = 1.0  # base user master scalar before boost (0..1)
        self._logical_master_db = 0.0   # base user master level in dB before boost
        self._anchor_scalar = 0.25      # real scalar captured before boost
        self._anchor_db = -20.0         # real dB captured before boost
        self._master_mute = False
        self._transition_muted = False
        self._transition_muted_master = False
        self._transition_muted_procs: set[str] = set()
        self._unmute_at = 0.0
        self._active_gain = max(1.0, min(MAX_BOOST_FACTOR, float(self.shared_gain.get())))
        self._did_startup_recovery = False
        self._master_initialized = False
        self._app_logical_vols: Dict[str, float] = {}
        self._sessions: Dict[str, dict] = {}
        self._icon_attempted: set[str] = set()

    def get_active_boost_gain(self) -> float:
        return self.shared_gain.get()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._running = True
        self._restore_on_exit = False
        self._thread = threading.Thread(target=self._run, name="AudioBridgeWorker", daemon=True)
        self._thread.start()

    def stop(self, restore_boost: bool = True, timeout: float = 1.2) -> None:
        with self._lock:
            self._restore_on_exit = bool(restore_boost)
        self._running = False
        self._wake.set()
        if self._thread is not None and self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=timeout)

    def set_active(self, active: bool) -> None:
        with self._lock:
            self._active = bool(active)
            if active:
                self._force_refresh = True
        self._wake.set()

    def request_refresh(self) -> None:
        with self._lock:
            self._force_refresh = True
        self._wake.set()

    def request_boost_reapply(self) -> None:
        with self._lock:
            self._boost_dirty = True
            self._force_refresh = True
        self._wake.set()

    def get_snapshot(self) -> Tuple[dict, List[dict]]:
        with self._snap_lock:
            return dict(self._snap_master), [dict(s) for s in self._snap_sessions]

    def set_master_volume(self, val: float) -> None:
        val = max(0.0, min(1.0, float(val)))
        with self._lock:
            self._pending_master_vol = val
            self._recent_master_write = time.monotonic()
        with self._snap_lock:
            self._snap_master["volume"] = val
        self._wake.set()

    def set_master_mute(self, muted: bool) -> None:
        muted = bool(muted)
        with self._lock:
            self._pending_master_mute = muted
            self._recent_master_write = time.monotonic()
        with self._snap_lock:
            self._snap_master["muted"] = muted
        self._wake.set()

    def set_app_volume(self, proc_name: str, val: float) -> None:
        proc = proc_name.lower()
        val = max(0.0, min(MAX_BOOST_FACTOR, float(val)))
        with self._lock:
            self._pending_app_vols[proc] = val
            self._recent_writes[proc] = time.monotonic()
        with self._snap_lock:
            for s in self._snap_sessions:
                if s["proc_name"] == proc:
                    s["volume"] = val
                    break
        self._wake.set()

    def set_app_boost(self, proc_name: str, boost_cap: float, target_volume: Optional[float] = None) -> None:
        """Set or remove boost ceiling for an app and optionally jump its logical volume."""
        proc = proc_name.lower()
        cap = max(1.0, min(MAX_BOOST_FACTOR, float(boost_cap)))
        if abs(cap - 1.0) < 0.005:
            cap = 1.0
        with self._lock:
            self._pending_boost_changes[proc] = cap
            self._boost_dirty = True
            self._recent_writes[proc] = time.monotonic()
            self._recent_master_write = time.monotonic()
            if target_volume is not None:
                tv = max(0.0, min(cap, float(target_volume)))
                self._pending_app_vols[proc] = tv
        with self._snap_lock:
            for s in self._snap_sessions:
                if s["proc_name"] == proc:
                    s["boost_cap"] = cap
                    if target_volume is not None:
                        s["volume"] = max(0.0, min(cap, float(target_volume)))
                    break
        self._wake.set()

    def notify_external_app_volume(self, proc_name: str, logical_vol: float) -> None:
        """Push live ducking/restore volume from watchdog_loop straight to Quick Mixer UI."""
        proc = (proc_name or "").lower()
        if not proc:
            return
        now = time.monotonic()
        with self._lock:
            if (now - self._recent_writes.get(proc, 0.0)) < self.LOCAL_WRITE_GRACE:
                return
        lv = max(0.0, min(MAX_BOOST_FACTOR, float(logical_vol)))
        muted = False
        changed = False
        with self._snap_lock:
            for s in self._snap_sessions:
                if s["proc_name"] == proc:
                    muted = bool(s.get("muted", False))
                    if abs(float(s.get("volume", lv)) - lv) > 0.004:
                        s["volume"] = lv
                        changed = True
                    break
        if changed:
            self._app_logical_vols[proc] = lv
            self.app_state_changed.emit(proc, lv, muted)

    def set_app_mute(self, proc_name: str, muted: bool) -> None:
        proc = proc_name.lower()
        muted = bool(muted)
        with self._lock:
            self._pending_app_mutes[proc] = muted
            self._recent_writes[proc] = time.monotonic()
        with self._snap_lock:
            for s in self._snap_sessions:
                if s["proc_name"] == proc:
                    s["muted"] = muted
                    break
        self._wake.set()

    # ------------------------------------------------------------------
    # Boost Helper (worker-thread-only)
    # ------------------------------------------------------------------
    def _read_boost_caps(self) -> Dict[str, float]:
        with self.config_lock:
            raw = self.config_ref.get("app_boosts", {})
            if not isinstance(raw, dict):
                return {}
            out: Dict[str, float] = {}
            for k, v in raw.items():
                try:
                    fv = max(1.0, min(MAX_BOOST_FACTOR, float(v)))
                    if fv > 1.005:
                        out[str(k).strip().lower()] = fv
                except Exception:
                    continue
            return out

    def _compute_target_gain(self, boost_caps: Dict[str, float]) -> float:
        """Compute safe headroom gain factor using the endpoint's real dB headroom."""
        desired = 1.0
        for proc in self._sessions:
            cap = boost_caps.get(proc, 1.0)
            if cap <= 1.005:
                continue
            lv = self._app_logical_vols.get(proc, 1.0)
            if lv > desired:
                desired = lv
        desired = max(1.0, min(MAX_BOOST_FACTOR, desired))
        if self._master_initialized:
            headroom_db = max(0.0, self._max_db - self._logical_master_db)
            headroom_cap = max(1.0, db_to_gain(headroom_db))
        else:
            headroom_cap = MAX_BOOST_FACTOR
        new_gain = min(desired, headroom_cap)
        return 1.0 if abs(new_gain - 1.0) < 0.005 else new_gain

    def _write_master_mute_hw_only(self, muted: bool) -> None:
        """Set endpoint hardware mute without changing the user's logical mute state."""
        for attempt in range(2):
            if self._master_ctrl is None or attempt == 1:
                self._master_ctrl, self._master_meter, self._master_name, self._master_id = _get_master_endpoint()
            if self._master_ctrl is None:
                return
            try:
                self._master_ctrl.SetMute(int(muted), None)
                return
            except Exception:
                self._master_ctrl = None

    def _write_app_mute_hw_only(self, proc: str, muted: bool) -> bool:
        """Set session hardware mute without altering entry['muted'] logical UI state."""
        entry = self._sessions.get(proc)
        if not entry or not entry["ctrls"]:
            return False
        ok = False
        for ctrl in entry["ctrls"]:
            try:
                ctrl.SetMute(int(muted), None)
                ok = True
            except Exception:
                pass
        return ok

    def _begin_transition_mute(self) -> None:
        """Mute Master endpoint AND every unmuted session so Voicemeeter/WASAPI cannot leak a spike."""
        self.shared_gain.set_transitioning(True)
        newly_muted = False
        if not self._master_mute and not self._transition_muted_master:
            self._write_master_mute_hw_only(True)
            self._transition_muted_master = True
            newly_muted = True
        for proc, entry in list(self._sessions.items()):
            if (not entry.get("muted", False)) and (proc not in self._transition_muted_procs):
                if self._write_app_mute_hw_only(proc, True):
                    self._transition_muted_procs.add(proc)
                    newly_muted = True
        if not self._transition_muted:
            self._transition_muted = True
            if newly_muted:
                time.sleep(GAIN_TRANSITION_SETTLE_SECS)
        elif newly_muted:
            time.sleep(0.03)
        self._unmute_at = time.monotonic() + GAIN_TRANSITION_MUTE_SECS

    def _maybe_finish_transition_mute(self, force: bool = False) -> None:
        if not self._transition_muted:
            return
        if not force and time.monotonic() < self._unmute_at:
            return
        try:
            for proc in list(self._transition_muted_procs):
                entry = self._sessions.get(proc)
                if entry is not None and not entry.get("muted", False):
                    self._write_app_mute_hw_only(proc, False)
            self._transition_muted_procs.clear()
            if self._transition_muted_master:
                if not force:
                    time.sleep(0.02)
                if not self._master_mute:
                    self._write_master_mute_hw_only(False)
                self._transition_muted_master = False
        finally:
            self._transition_muted = False
            self._unmute_at = 0.0
            self.shared_gain.set_transitioning(False)

    def _apply_gain_stage(self, new_gain: float, boost_caps: Dict[str, float], force_write_all: bool = False) -> None:
        """Transition hardware master (in dB!) & linear app sessions with 0.00 dB net change on other apps."""
        if not self._master_initialized:
            return
        old_gain = self._active_gain
        prev_db = self._master_db
        new_gain = 1.0 if abs(new_gain - 1.0) < 0.005 else max(1.0, min(MAX_BOOST_FACTOR, float(new_gain)))
        target_db = max(self._min_db, min(self._max_db, self._logical_master_db + (0.0 if new_gain <= 1.005 else gain_to_db(new_gain))))
        predicted_gain = 1.0 if new_gain <= 1.005 else max(1.0, min(MAX_BOOST_FACTOR, db_to_gain(target_db - self._logical_master_db)))
        gain_changed = abs(new_gain - old_gain) > 0.004

        if gain_changed:
            now = time.monotonic()
            with self._lock:
                self._recent_master_write = now + GAIN_TRANSITION_MUTE_SECS
                for proc in self._sessions:
                    self._recent_writes[proc] = now + GAIN_TRANSITION_MUTE_SECS
            self._begin_transition_mute()

        if new_gain > old_gain + 0.004:
            # Increasing gain: FIRST attenuate non-boosted sessions in linear amplitude
            # matching the exact dB boost we're about to apply to Master!
            for proc, entry in self._sessions.items():
                lv = self._app_logical_vols.get(proc, hw_to_logical(entry["volume"], old_gain))
                new_hw = logical_to_hw(lv, predicted_gain)
                if new_hw < entry["volume"] - 0.002:
                    self._write_app_vol_hw(proc, new_hw)
            # THEN raise Master in exact decibels and read back the real snapped dB
            self._write_master_vol_db(target_db)
            actual_gain = 1.0 if new_gain <= 1.005 else max(1.0, db_to_gain(self._master_db - self._logical_master_db))
            if abs(actual_gain - 1.0) < 0.005:
                actual_gain = 1.0
            # Fine-align all sessions (including boosted app & 0.5 dB step compensation)
            for proc, entry in self._sessions.items():
                lv = self._app_logical_vols.get(proc, hw_to_logical(entry["volume"], old_gain))
                new_hw = logical_to_hw(lv, actual_gain)
                if force_write_all or abs(new_hw - entry["volume"]) > 0.0005:
                    self._write_app_vol_hw(proc, new_hw)
        elif new_gain < old_gain - 0.004:
            # Decreasing gain: FIRST lower Master in exact decibels
            self._write_master_vol_db(target_db)
            actual_gain = 1.0 if new_gain <= 1.005 else max(1.0, db_to_gain(self._master_db - self._logical_master_db))
            if abs(actual_gain - 1.0) < 0.005:
                actual_gain = 1.0
            # THEN raise sessions to exact compensated linear amplitude
            for proc, entry in self._sessions.items():
                lv = self._app_logical_vols.get(proc, hw_to_logical(entry["volume"], old_gain))
                new_hw = logical_to_hw(lv, actual_gain)
                if force_write_all or abs(new_hw - entry["volume"]) > 0.0005:
                    self._write_app_vol_hw(proc, new_hw)
        else:
            if force_write_all or abs(target_db - self._master_db) > 0.3:
                self._write_master_vol_db(target_db)
            actual_gain = 1.0 if new_gain <= 1.005 else max(1.0, db_to_gain(self._master_db - self._logical_master_db))
            if abs(actual_gain - 1.0) < 0.005:
                actual_gain = 1.0
            if force_write_all:
                for proc, entry in self._sessions.items():
                    lv = self._app_logical_vols.get(proc, hw_to_logical(entry["volume"], actual_gain))
                    new_hw = logical_to_hw(lv, actual_gain)
                    if abs(new_hw - entry["volume"]) > 0.002:
                        self._write_app_vol_hw(proc, new_hw)

        # Keep base anchor synced whenever we drop back to unity
        if actual_gain <= 1.005:
            self._logical_master_db = self._master_db
            self._logical_master_vol = self._master_vol
            self._anchor_scalar = self._master_vol
            self._anchor_db = self._master_db

        real_changed = abs(actual_gain - old_gain) > 0.004
        self._active_gain = actual_gain
        self.shared_gain.set(actual_gain)

        if real_changed and self.on_active_gain_changed_fn is not None:
            try:
                self.on_active_gain_changed_fn(round(actual_gain, 4))
            except Exception:
                pass
        if real_changed and self.log_event_fn is not None:
            try:
                self.log_event_fn(
                    "BOOST",
                    f"Gain {old_gain:.2f}× -> {actual_gain:.2f}× (Master {prev_db:.1f} -> {self._master_db:.1f} dB, muted {int(GAIN_TRANSITION_MUTE_SECS * 1000)}ms)",
                )
            except Exception:
                pass
        if real_changed or force_write_all:
            self.boost_state_changed.emit(actual_gain, self._master_vol)

        self._publish_snapshot(boost_caps)

    def _restore_boost_to_unity(self) -> None:
        """Restore hardware Master (exact dB!) and session volumes back to G=1.0 on clean exit."""
        try:
            if self._active_gain <= 1.005:
                if self.on_active_gain_changed_fn is not None:
                    try:
                        self.on_active_gain_changed_fn(1.0)
                    except Exception:
                        pass
                return
            old_gain = self._active_gain
            self._begin_transition_mute()
            # Lower Master FIRST using exact dB so zero blast and exact return to original volume
            if self._master_initialized:
                self._write_master_vol_db(self._logical_master_db)
            for proc, entry in list(self._sessions.items()):
                lv = self._app_logical_vols.get(proc, hw_to_logical(entry["volume"], old_gain))
                self._write_app_vol_hw(proc, max(0.0, min(1.0, lv)))
            self._active_gain = 1.0
            self.shared_gain.set(1.0)
        finally:
            self._maybe_finish_transition_mute(force=True)
        if self.on_active_gain_changed_fn is not None:
            try:
                self.on_active_gain_changed_fn(1.0)
            except Exception:
                pass

    def _publish_snapshot(self, boost_caps: Optional[Dict[str, float]] = None) -> None:
        if boost_caps is None:
            boost_caps = self._read_boost_caps()
        gain = self._active_gain
        master_dict = {
            "name": self._master_name,
            "id": self._master_id,
            "volume": self._logical_master_vol,
            "hw_volume": self._master_vol,
            "boost_gain": gain,
            "muted": self._master_mute,
        }
        sessions_list = []
        for e in self._sessions.values():
            proc = e["proc_name"]
            cap = boost_caps.get(proc, 1.0)
            lv = self._app_logical_vols.get(proc, hw_to_logical(e["volume"], gain))
            sessions_list.append(
                {
                    "proc_name": proc,
                    "exe_path": e["exe_path"],
                    "display_name": e["display_name"],
                    "volume": lv,
                    "hw_volume": e["volume"],
                    "boost_cap": cap,
                    "effective_gain": min(lv, gain) if cap > 1.005 else lv,
                    "muted": e["muted"],
                }
            )
        with self._snap_lock:
            self._snap_master = dict(master_dict)
            self._snap_sessions = [dict(s) for s in sessions_list]
        self.sessions_ready.emit(master_dict, sessions_list)

    # ------------------------------------------------------------------
    # Worker Loop
    # ------------------------------------------------------------------
    def _run(self) -> None:
        comtypes.CoInitialize()
        last_full = 0.0
        last_vol_sync = 0.0
        last_peak = 0.0
        last_dev_check = 0.0
        did_initial_warm = False
        try:
            while self._running:
                now = time.monotonic()
                self._maybe_finish_transition_mute()
                self._flush_pending_writes()

                with self._lock:
                    active = self._active
                    force = self._force_refresh
                    if force:
                        self._force_refresh = False

                if (not did_initial_warm) or force or (active and (now - last_full) >= self.FULL_REFRESH_INTERVAL):
                    did_initial_warm = True
                    self._do_full_refresh()
                    last_full = time.monotonic()
                    last_vol_sync = last_full
                    last_dev_check = last_full
                elif (not active) and self._active_gain > 1.005 and (now - last_full) >= 3.0:
                    # Periodically check while hidden so exiting the last boosted app restores Master
                    self._do_full_refresh()
                    last_full = time.monotonic()
                    last_vol_sync = last_full
                    last_dev_check = last_full

                if active:
                    now = time.monotonic()
                    if (now - last_dev_check) >= 0.8:
                        last_dev_check = now
                        cur_id = self._safe_default_dev_id()
                        if cur_id is not None and cur_id != self._master_id:
                            self._do_full_refresh()
                            last_full = time.monotonic()

                    if (now - last_peak) >= self.PEAK_INTERVAL:
                        last_peak = now
                        self._emit_peaks()

                    if (now - last_vol_sync) >= self.VOL_SYNC_INTERVAL:
                        last_vol_sync = now
                        self._sync_external_volumes()

                    sleep_for = self.PEAK_INTERVAL
                else:
                    # Light idle when hidden (check faster only while boost gain > 1.0)
                    sleep_for = 1.5 if self._active_gain > 1.005 else 1.0

                if self._transition_muted:
                    remaining = max(0.01, self._unmute_at - time.monotonic())
                    sleep_for = min(sleep_for, remaining)

                self._wake.wait(timeout=sleep_for)
                self._wake.clear()
        finally:
            if self._restore_on_exit:
                try:
                    self._restore_boost_to_unity()
                except Exception:
                    pass
            self._maybe_finish_transition_mute(force=True)
            self._master_ctrl = None
            self._master_meter = None
            self._enumerator = None
            self._sessions.clear()
            comtypes.CoUninitialize()

    def _safe_default_dev_id(self) -> Optional[str]:
        if self._enumerator is None:
            try:
                self._enumerator = AudioUtilities.GetDeviceEnumerator()
            except Exception:
                return None
        dev_id = _get_default_playback_id(self._enumerator)
        if dev_id is None:
            try:
                self._enumerator = AudioUtilities.GetDeviceEnumerator()
                dev_id = _get_default_playback_id(self._enumerator)
            except Exception:
                self._enumerator = None
        return dev_id

    def _flush_pending_writes(self) -> None:
        with self._lock:
            m_vol = self._pending_master_vol
            m_mute = self._pending_master_mute
            self._pending_master_vol = None
            self._pending_master_mute = None
            app_vols = self._pending_app_vols
            app_mutes = self._pending_app_mutes
            boost_changes = self._pending_boost_changes
            boost_dirty = self._boost_dirty
            self._pending_app_vols = {}
            self._pending_app_mutes = {}
            self._pending_boost_changes = {}
            self._boost_dirty = False

        gain_recompute_needed = bool(boost_changes or boost_dirty)
        boost_caps = self._read_boost_caps()

        if m_vol is not None:
            self._logical_master_vol = max(0.0, min(1.0, float(m_vol)))
            if self._active_gain <= 1.005 and not boost_changes and not boost_dirty:
                self._write_master_vol_hw(self._logical_master_vol)
                self._master_initialized = True
                self._anchor_scalar = self._master_vol
                self._anchor_db = self._master_db
                self._logical_master_db = self._master_db
            else:
                self._logical_master_db = _scalar_to_db_anchored(
                    self._logical_master_vol,
                    self._anchor_scalar,
                    self._anchor_db,
                    self._min_db,
                    self._max_db,
                )
                self._master_initialized = True
                gain_recompute_needed = True

        if m_mute is not None:
            self._transition_muted_master = False
            self._write_master_mute(m_mute)
            if not self._transition_muted_procs:
                self._transition_muted = False
                self._unmute_at = 0.0
                self.shared_gain.set_transitioning(False)

        if app_vols or app_mutes or boost_changes:
            main_source = ""
            if self.on_manual_main_adjust_fn is not None:
                with self.config_lock:
                    curr = self.config_ref.get("current_profile", "Default")
                    main_source = (
                        self.config_ref.get("profiles", {}).get(curr, {}).get("main_source", "") or ""
                    ).lower()

            for proc, cap in boost_changes.items():
                if cap <= 1.005:
                    boost_caps.pop(proc, None)
                    if proc in self._app_logical_vols and self._app_logical_vols[proc] > 1.0:
                        self._app_logical_vols[proc] = 1.0
                else:
                    boost_caps[proc] = cap

            refreshed_once = False
            for proc, logical_val in app_vols.items():
                cap = boost_caps.get(proc, 1.0)
                clamped_lv = max(0.0, min(cap, float(logical_val)))
                self._app_logical_vols[proc] = clamped_lv
                if cap > 1.005:
                    gain_recompute_needed = True
                    if abs(self._compute_target_gain(boost_caps) - self._active_gain) <= 0.004:
                        hw_val = logical_to_hw(clamped_lv, self._active_gain)
                        if not self._write_app_vol_hw(proc, hw_val) and not refreshed_once:
                            self._do_full_refresh()
                            refreshed_once = True
                            self._write_app_vol_hw(proc, logical_to_hw(clamped_lv, self._active_gain))
                else:
                    hw_val = logical_to_hw(clamped_lv, self._active_gain)
                    if not self._write_app_vol_hw(proc, hw_val) and not refreshed_once:
                        self._do_full_refresh()
                        refreshed_once = True
                        self._write_app_vol_hw(proc, logical_to_hw(clamped_lv, self._active_gain))
                if main_source and proc == main_source and self.on_manual_main_adjust_fn:
                    try:
                        self.on_manual_main_adjust_fn()
                    except Exception:
                        pass

            for proc, muted in app_mutes.items():
                self._transition_muted_procs.discard(proc)
                if not self._write_app_mute(proc, muted) and not refreshed_once:
                    self._do_full_refresh()
                    refreshed_once = True
                    self._write_app_mute(proc, muted)

        if gain_recompute_needed:
            new_gain = self._compute_target_gain(boost_caps)
            self._apply_gain_stage(new_gain, boost_caps)

    def _write_master_vol_hw(self, val: float) -> None:
        val = max(0.0, min(1.0, float(val)))
        for attempt in range(2):
            if self._master_ctrl is None or attempt == 1:
                self._master_ctrl, self._master_meter, self._master_name, self._master_id = _get_master_endpoint()
            if self._master_ctrl is None:
                return
            try:
                self._master_ctrl.SetMasterVolumeLevelScalar(val, None)
                self._master_vol = float(self._master_ctrl.GetMasterVolumeLevelScalar())
                self._master_db = float(self._master_ctrl.GetMasterVolumeLevel())
                return
            except Exception:
                self._master_ctrl = None

    def _write_master_vol_db(self, db_val: float) -> None:
        db_val = max(self._min_db, min(self._max_db, float(db_val)))
        for attempt in range(2):
            if self._master_ctrl is None or attempt == 1:
                self._master_ctrl, self._master_meter, self._master_name, self._master_id = _get_master_endpoint()
            if self._master_ctrl is None:
                return
            try:
                self._master_ctrl.SetMasterVolumeLevel(db_val, None)
                self._master_db = float(self._master_ctrl.GetMasterVolumeLevel())
                self._master_vol = float(self._master_ctrl.GetMasterVolumeLevelScalar())
                return
            except Exception:
                self._master_ctrl = None

    def _write_master_mute(self, muted: bool) -> None:
        for attempt in range(2):
            if self._master_ctrl is None or attempt == 1:
                self._master_ctrl, self._master_meter, self._master_name, self._master_id = _get_master_endpoint()
            if self._master_ctrl is None:
                return
            try:
                self._master_ctrl.SetMute(int(muted), None)
                self._master_mute = muted
                return
            except Exception:
                self._master_ctrl = None

    def _write_app_vol_hw(self, proc: str, hw_val: float) -> bool:
        entry = self._sessions.get(proc)
        if not entry or not entry["ctrls"]:
            return False
        hw_val = max(0.0, min(1.0, float(hw_val)))
        ok = True
        for ctrl in entry["ctrls"]:
            try:
                ctrl.SetMasterVolume(hw_val, None)
            except Exception:
                ok = False
        if ok:
            entry["volume"] = hw_val
        return ok

    def _write_app_mute(self, proc: str, muted: bool) -> bool:
        entry = self._sessions.get(proc)
        if not entry or not entry["ctrls"]:
            return False
        ok = True
        for ctrl in entry["ctrls"]:
            try:
                ctrl.SetMute(int(muted), None)
            except Exception:
                ok = False
        if ok:
            entry["muted"] = muted
        return ok

    def _do_full_refresh(self) -> None:
        vol_iface, meter_iface, dev_name, dev_id = _get_master_endpoint()
        self._master_ctrl = vol_iface
        self._master_meter = meter_iface
        self._master_name = dev_name
        self._master_id = dev_id

        boost_caps = self._read_boost_caps()
        prev_gain = self._active_gain

        now = time.monotonic()
        with self._lock:
            master_recent = (now - self._recent_master_write) < self.LOCAL_WRITE_GRACE

        if vol_iface is not None and not master_recent and not self._transition_muted:
            try:
                try:
                    min_db, max_db, _step_db = vol_iface.GetVolumeRange()
                    self._min_db = float(min_db)
                    self._max_db = float(max_db)
                except Exception:
                    pass
                hw_m = float(vol_iface.GetMasterVolumeLevelScalar())
                hw_db = float(vol_iface.GetMasterVolumeLevel())
                self._master_vol = hw_m
                self._master_db = hw_db
                self._master_mute = bool(vol_iface.GetMute())
                if not self._did_startup_recovery:
                    if prev_gain > 1.005:
                        self._logical_master_db = max(self._min_db, min(self._max_db, hw_db - gain_to_db(prev_gain)))
                        self._logical_master_vol = _db_to_scalar_anchored(
                            self._logical_master_db, self._anchor_scalar, self._anchor_db, self._min_db, self._max_db
                        )
                    else:
                        self._logical_master_db = hw_db
                        self._logical_master_vol = hw_m
                        self._anchor_scalar = hw_m
                        self._anchor_db = hw_db
                elif prev_gain <= 1.005:
                    self._logical_master_db = hw_db
                    self._logical_master_vol = hw_m
                    self._anchor_scalar = hw_m
                    self._anchor_db = hw_db
                else:
                    # Only update logical master if hardware drifted significantly outside 0.5 dB stepping
                    expected_db = max(self._min_db, min(self._max_db, self._logical_master_db + gain_to_db(prev_gain)))
                    if abs(hw_db - expected_db) > 0.6:
                        self._logical_master_db = max(self._min_db, min(self._max_db, hw_db - gain_to_db(prev_gain)))
                        self._logical_master_vol = _db_to_scalar_anchored(
                            self._logical_master_db, self._anchor_scalar, self._anchor_db, self._min_db, self._max_db
                        )
                self._master_initialized = True
            except Exception:
                pass

        fresh = _enumerate_grouped_sessions()
        with self._lock:
            recent = dict(self._recent_writes)

        for proc, entry in fresh.items():
            cap = boost_caps.get(proc, 1.0)
            is_recent = (now - recent.get(proc, 0.0)) < self.LOCAL_WRITE_GRACE
            if (is_recent or (self._transition_muted and proc in self._transition_muted_procs)) and proc in self._sessions:
                entry["volume"] = self._sessions[proc]["volume"]
                entry["muted"] = self._sessions[proc]["muted"]
                continue

            hw_v = float(entry["volume"])
            prev_lv = self._app_logical_vols.get(proc)
            if (not self._did_startup_recovery) and prev_gain > 1.005:
                # Recover logical level from persisted crash-recovery gain
                lv = max(0.0, min(cap, hw_to_logical(hw_v, prev_gain)))
                self._app_logical_vols[proc] = lv
            elif proc not in self._sessions and cap > 1.005:
                # Boosted app just launched: jump to its configured boost ceiling
                self._app_logical_vols[proc] = cap
            elif prev_gain > 1.005 and cap > 1.005 and hw_v >= 0.99 and prev_lv is not None and prev_lv > prev_gain:
                # Preserve desired boost target when headroom-limited at hardware 100%
                pass
            else:
                self._app_logical_vols[proc] = max(0.0, min(cap, hw_to_logical(hw_v, prev_gain)))

        # Drop exited apps from logical cache so their boost releases when they close
        for gone in [p for p in self._app_logical_vols if p not in fresh]:
            del self._app_logical_vols[gone]

        self._sessions = fresh
        self._did_startup_recovery = True

        # Recompute & gain-stage whenever active boosted apps change (launch/exit/headroom)
        new_gain = self._compute_target_gain(boost_caps)
        if abs(new_gain - prev_gain) > 0.004 or any(
            abs(logical_to_hw(self._app_logical_vols.get(p, 0.0), new_gain) - e["volume"]) > 0.015
            for p, e in fresh.items()
            if (p in boost_caps or (new_gain > 1.005 and e["volume"] * new_gain > boost_caps.get(p, 1.0) + 0.02))
            and (now - recent.get(p, 0.0)) >= self.LOCAL_WRITE_GRACE
        ):
            self._apply_gain_stage(new_gain, boost_caps)
        else:
            self._publish_snapshot(boost_caps)

        # Lazily extract unseen executable icons off the UI thread
        for e in fresh.values():
            exe = e.get("exe_path", "")
            if exe and exe.lower() not in self._icon_attempted:
                self._icon_attempted.add(exe.lower())
                qimg = extract_exe_qimage(exe, size=48)
                if qimg is not None:
                    self.icon_ready.emit(exe, qimg)

    def _emit_peaks(self) -> None:
        peaks: Dict[str, float] = {}
        max_app_peak = 0.0
        for proc, entry in self._sessions.items():
            p = 0.0
            for meter in entry["meters"]:
                try:
                    val = float(meter.GetPeakValue())
                    if val > p:
                        p = val
                except Exception:
                    pass
            p = max(0.0, min(1.0, p))
            peaks[proc] = p
            if not entry["muted"] and p > max_app_peak:
                max_app_peak = p

        master_peak = max_app_peak
        if self._master_meter is not None and not self._master_mute:
            try:
                mp = max(0.0, min(1.0, float(self._master_meter.GetPeakValue())))
                if mp > master_peak:
                    master_peak = mp
            except Exception:
                pass

        self.peaks_ready.emit(peaks, master_peak)

    def _sync_external_volumes(self) -> None:
        now = time.monotonic()
        with self._lock:
            master_recent = (now - self._recent_master_write) < self.LOCAL_WRITE_GRACE
            recent = dict(self._recent_writes)

        gain = self._active_gain
        boost_caps = self._read_boost_caps()

        if self._master_ctrl is not None and not master_recent and not self._transition_muted:
            try:
                hw_vol = float(self._master_ctrl.GetMasterVolumeLevelScalar())
                hw_db = float(self._master_ctrl.GetMasterVolumeLevel())
                mute = bool(self._master_ctrl.GetMute())
                changed = (abs(hw_db - self._master_db) > 0.35 if gain > 1.005 else abs(hw_vol - self._master_vol) > 0.008)
                if changed or mute != self._master_mute:
                    self._master_vol = hw_vol
                    self._master_db = hw_db
                    self._master_mute = mute
                    if gain <= 1.005:
                        self._logical_master_vol = hw_vol
                        self._logical_master_db = hw_db
                        self._anchor_scalar = hw_vol
                        self._anchor_db = hw_db
                    else:
                        self._logical_master_db = max(self._min_db, min(self._max_db, hw_db - gain_to_db(gain)))
                        self._logical_master_vol = _db_to_scalar_anchored(
                            self._logical_master_db, self._anchor_scalar, self._anchor_db, self._min_db, self._max_db
                        )
                    with self._snap_lock:
                        self._snap_master["volume"] = self._logical_master_vol
                        self._snap_master["hw_volume"] = hw_vol
                        self._snap_master["muted"] = mute
                    self.master_changed.emit(self._logical_master_vol, mute)
                    if gain > 1.005:
                        new_gain = self._compute_target_gain(boost_caps)
                        if abs(new_gain - gain) > 0.02:
                            self._apply_gain_stage(new_gain, boost_caps)
            except Exception:
                pass

        for proc, entry in list(self._sessions.items()):
            if (now - recent.get(proc, 0.0)) < self.LOCAL_WRITE_GRACE:
                continue
            if self._transition_muted and proc in self._transition_muted_procs:
                continue
            active_ctrl = _select_active_session_ctrl(entry)
            if active_ctrl is None:
                continue
            try:
                hw_vol = float(active_ctrl.GetMasterVolume())
                mute = bool(active_ctrl.GetMute())
                if abs(hw_vol - entry["volume"]) > 0.006 or mute != entry["muted"]:
                    entry["volume"] = hw_vol
                    entry["muted"] = mute
                    cap = boost_caps.get(proc, 1.0)
                    prev_lv = self._app_logical_vols.get(proc, hw_to_logical(hw_vol, gain))
                    if gain > 1.005 and cap > 1.005 and hw_vol >= 0.99 and prev_lv > gain:
                        lv = prev_lv
                    else:
                        lv = max(0.0, min(cap, hw_to_logical(hw_vol, gain)))
                        self._app_logical_vols[proc] = lv
                    with self._snap_lock:
                        for s in self._snap_sessions:
                            if s["proc_name"] == proc:
                                s["volume"] = lv
                                s["hw_volume"] = hw_vol
                                s["muted"] = mute
                                break
                    self.app_state_changed.emit(proc, lv, mute)
            except Exception:
                pass
