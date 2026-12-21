"""Background COM audio worker thread for zero-stall Quick Mixer UI."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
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


def _enumerate_grouped_sessions():
    """Return dict proc_name -> {proc_name, exe_path, display_name, volume, muted, ctrls, meters}."""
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
                    }
                else:
                    grouped[proc_name]["ctrls"].append(ctrl)
                    if meter is not None:
                        grouped[proc_name]["meters"].append(meter)
            except Exception:
                continue
    except Exception:
        pass
    return grouped


# ---------------------------------------------------------------------------
# Off-UI-Thread Audio Bridge Worker
# ---------------------------------------------------------------------------
class AudioBridgeWorker(QObject):
    """Handles all CoreAudio COM enumeration, peak polling, and coalesced writes off the UI thread."""

    sessions_ready = Signal(dict, list)       # (master_dict, sessions_list)
    peaks_ready = Signal(dict, float)         # ({proc_name: float}, master_peak)
    master_changed = Signal(float, bool)      # (vol, muted)
    app_state_changed = Signal(str, float, bool)  # (proc_name, vol, muted)
    icon_ready = Signal(str, object)          # (exe_path, QImage)

    PEAK_INTERVAL = 0.033       # ~30 Hz real peak polling while flyout is open
    FULL_REFRESH_INTERVAL = 1.4 # Full session enumeration while flyout is open
    VOL_SYNC_INTERVAL = 0.25    # Poll external volume/mute edits while flyout is open
    LOCAL_WRITE_GRACE = 0.35    # Ignore read-back jitter right after user drags slider

    def __init__(
        self,
        config_ref: dict,
        config_lock: threading.RLock,
        on_manual_main_adjust_fn: Optional[Callable[[], None]] = None,
    ):
        super().__init__()
        self.config_ref = config_ref
        self.config_lock = config_lock
        self.on_manual_main_adjust_fn = on_manual_main_adjust_fn

        self._running = False
        self._active = False  # True while Quick Mixer flyout is visible
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None

        self._force_refresh = True
        self._pending_master_vol: Optional[float] = None
        self._pending_master_mute: Optional[bool] = None
        self._pending_app_vols: Dict[str, float] = {}
        self._pending_app_mutes: Dict[str, bool] = {}
        self._recent_writes: Dict[str, float] = {}
        self._recent_master_write = 0.0

        # Snapshot readable immediately on UI Frame 0 without locking COM
        self._snap_lock = threading.Lock()
        self._snap_master = {
            "name": "Master Output",
            "id": None,
            "volume": 1.0,
            "muted": False,
        }
        self._snap_sessions: List[dict] = []

        # Worker-thread-only COM state
        self._enumerator = None
        self._master_ctrl = None
        self._master_meter = None
        self._master_name = "Master Output"
        self._master_id = None
        self._master_vol = 1.0
        self._master_mute = False
        self._sessions: Dict[str, dict] = {}
        self._icon_attempted: set[str] = set()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._running = True
        self._thread = threading.Thread(target=self._run, name="AudioBridgeWorker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        self._wake.set()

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
        val = max(0.0, min(1.0, float(val)))
        with self._lock:
            self._pending_app_vols[proc] = val
            self._recent_writes[proc] = time.monotonic()
        with self._snap_lock:
            for s in self._snap_sessions:
                if s["proc_name"] == proc:
                    s["volume"] = val
                    break
        self._wake.set()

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
                    # Completely idle when flyout is hidden (0% CPU)
                    sleep_for = 1.0

                self._wake.wait(timeout=sleep_for)
                self._wake.clear()
        finally:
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
            self._pending_app_vols = {}
            self._pending_app_mutes = {}

        if m_vol is not None:
            self._write_master_vol(m_vol)
        if m_mute is not None:
            self._write_master_mute(m_mute)

        if app_vols or app_mutes:
            main_source = ""
            if self.on_manual_main_adjust_fn is not None:
                with self.config_lock:
                    curr = self.config_ref.get("current_profile", "Default")
                    main_source = (
                        self.config_ref.get("profiles", {}).get(curr, {}).get("main_source", "") or ""
                    ).lower()

            refreshed_once = False
            for proc, val in app_vols.items():
                if not self._write_app_vol(proc, val) and not refreshed_once:
                    self._do_full_refresh()
                    refreshed_once = True
                    self._write_app_vol(proc, val)
                if main_source and proc == main_source and self.on_manual_main_adjust_fn:
                    try:
                        self.on_manual_main_adjust_fn()
                    except Exception:
                        pass

            for proc, muted in app_mutes.items():
                if not self._write_app_mute(proc, muted) and not refreshed_once:
                    self._do_full_refresh()
                    refreshed_once = True
                    self._write_app_mute(proc, muted)

    def _write_master_vol(self, val: float) -> None:
        for attempt in range(2):
            if self._master_ctrl is None or attempt == 1:
                self._master_ctrl, self._master_meter, self._master_name, self._master_id = _get_master_endpoint()
            if self._master_ctrl is None:
                return
            try:
                self._master_ctrl.SetMasterVolumeLevelScalar(val, None)
                self._master_vol = val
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

    def _write_app_vol(self, proc: str, val: float) -> bool:
        entry = self._sessions.get(proc)
        if not entry or not entry["ctrls"]:
            return False
        ok = True
        for ctrl in entry["ctrls"]:
            try:
                ctrl.SetMasterVolume(val, None)
            except Exception:
                ok = False
        if ok:
            entry["volume"] = val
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

        now = time.monotonic()
        with self._lock:
            master_recent = (now - self._recent_master_write) < self.LOCAL_WRITE_GRACE

        if vol_iface is not None and not master_recent:
            try:
                self._master_vol = float(vol_iface.GetMasterVolumeLevelScalar())
                self._master_mute = bool(vol_iface.GetMute())
            except Exception:
                pass

        fresh = _enumerate_grouped_sessions()
        with self._lock:
            recent = dict(self._recent_writes)
        for proc, entry in fresh.items():
            if (now - recent.get(proc, 0.0)) < self.LOCAL_WRITE_GRACE and proc in self._sessions:
                entry["volume"] = self._sessions[proc]["volume"]
                entry["muted"] = self._sessions[proc]["muted"]

        self._sessions = fresh

        master_dict = {
            "name": self._master_name,
            "id": self._master_id,
            "volume": self._master_vol,
            "muted": self._master_mute,
        }
        sessions_list = [
            {
                "proc_name": e["proc_name"],
                "exe_path": e["exe_path"],
                "display_name": e["display_name"],
                "volume": e["volume"],
                "muted": e["muted"],
            }
            for e in fresh.values()
        ]

        with self._snap_lock:
            self._snap_master = dict(master_dict)
            self._snap_sessions = [dict(s) for s in sessions_list]

        self.sessions_ready.emit(master_dict, sessions_list)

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

        if self._master_ctrl is not None and not master_recent:
            try:
                vol = float(self._master_ctrl.GetMasterVolumeLevelScalar())
                mute = bool(self._master_ctrl.GetMute())
                if abs(vol - self._master_vol) > 0.005 or mute != self._master_mute:
                    self._master_vol = vol
                    self._master_mute = mute
                    with self._snap_lock:
                        self._snap_master["volume"] = vol
                        self._snap_master["muted"] = mute
                    self.master_changed.emit(vol, mute)
            except Exception:
                pass

        for proc, entry in list(self._sessions.items()):
            if (now - recent.get(proc, 0.0)) < self.LOCAL_WRITE_GRACE:
                continue
            ctrls = entry.get("ctrls")
            if not ctrls:
                continue
            try:
                vol = float(ctrls[0].GetMasterVolume())
                mute = bool(ctrls[0].GetMute())
                if abs(vol - entry["volume"]) > 0.005 or mute != entry["muted"]:
                    entry["volume"] = vol
                    entry["muted"] = mute
                    with self._snap_lock:
                        for s in self._snap_sessions:
                            if s["proc_name"] == proc:
                                s["volume"] = vol
                                s["muted"] = mute
                                break
                    self.app_state_changed.emit(proc, vol, mute)
            except Exception:
                pass
