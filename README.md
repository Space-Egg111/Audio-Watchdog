# Audio Watchdog

Audio Watchdog is a lightweight Windows system tray utility that automatically manages your audio streams in real time. Whether you want to pause your music while watching a video, smoothly duck its volume during a call or notification, or adjust app volumes from a fast, keyboard-friendly floating mixer, Audio Watchdog handles it quietly in the background.

## Features

- **Automatic Ducking & Pausing:**
  - **Main Source:** The primary music or media app you want to control (e.g., `spotify.exe`).
  - **Pause Trigger:** Pauses your Main Source when the app plays audio (via Windows SMTC) and resumes when it stops.
  - **Duck Trigger:** Smoothly fades your Main Source down to a global or per-app ducking level while the trigger app is active.
  - **Ignore:** Skips the app completely for ducking, pausing, and auto-capping.
- **Overhauled 60fps Quick Mixer Flyout (PySide6 / Qt 6):**
  - **Instant Frame 0 open** backed by a dedicated off-UI-thread CoreAudio worker (`AudioBridgeWorker`) — no UI stalls on `GetAllSessions()`, device changes, or icon extraction, and coalesced async volume/mute writes so slider dragging stays silky-smooth.
  - **Two layouts:** Switch live between a **Compact Auto-Fit Card** (hugs active apps above the taskbar) and a **Full-Height Side Drawer** via Settings, the tray menu, or the expand/collapse button in the flyout header.
  - **Integrated VU meter sliders:** Custom `QPainter` sliders with live peak gradients, exponential decay ballistics, peak-hold ticks, pinned launch-volume marker ticks, mouse-wheel control (`Shift` for 1% fine steps), and full keyboard navigation (`↑↓`, `←→`, `Shift+←→`, `Home`/`End`, `M` Mute, `P` Pin, `R` Role, `Esc`).
  - Drag-safe smart sorting (reordering defers while dragging a slider) and pooled row reuse for flicker-free updates.
- **Three Live-Switchable Visual Styles:**
  - **Obsidian Studio:** Refined dark studio palette with sky-cyan accents and layered depth.
  - **Windows 11 Fluent:** Matches native Windows 11 Quick Settings / Volume Mixer dark surfaces.
  - **Compact Studio:** Dense flat pro-audio console where color is reserved strictly for status and live meters.
  - Switch themes instantly from **Settings → Appearance** or the **system tray menu**.
- **Resizable Settings & Live Monitor:**
  - Sidebar navigation across **Behavior**, **Live Apps** (with live inline peak bars, search, role selectors, and collapsible per-app duck sliders), **Pinned Volumes**, **Hotkeys**, **Appearance**, and **History** (filterable, searchable, color-coded event log).
  - Windows 11 DWM dark chrome, rounded corners, and smooth damped scrolling.
- **Configurable Global Hotkeys:** Manage all global shortcuts from the **Hotkeys** tab in Settings with instant live reload (no restart required), duplicate detection, and conflict warnings:
  - **Open Quick Mixer** (default: `Ctrl+Shift+Z`)
  - **Pause / Resume Watchdog** (default: unbound)
  - **Snooze Active Trigger** (default: unbound)
  - **Toggle Mic Guard** (default: unbound)
- **Pause Watchdog, Session-Only Snooze & Mic Guard:**
  - **Pause Watchdog:** Temporarily halts automatic ducking, pausing, and auto-capping while smoothly restoring any ducked/paused Main Source. Shows a distinct muted-slate tray icon state.
  - **Snooze Trigger:** Temporarily ignores the currently active trigger app for the current session without modifying `app_roles` in `settings.json`.
  - **Mic Guard:** Periodically keeps active microphone capture endpoints at 100%, toggleable via hotkey or directly in **Settings → Behavior**.
- **Profiles & Smart Controls:**
  - Multiple switchable profiles with independent Main Source, default role, grace period, fade speed, and per-app ducking levels.
  - **Auto-Cap & Pinned Start Volumes:** Automatically caps loud newly launched apps (never your Main Source) or restores pinned per-app launch volumes.
  - **Ignored Processes:** Searchable management list for apps excluded from auto-capping and default trigger rules, with an option to hide them from Quick Mixer.
  - **Multi-Session & Graceful Handling:** Reliable peak detection across apps that spawn multiple audio sessions (such as Chrome and Spotify), smart grace periods, manual volume adjustment detection, dynamic default output device switching, and atomic `settings.json` saves.

## Installation

### Using the Executable
1. Download `audio_watchdog.exe` from the [Releases](https://github.com/Space-Egg111/Audio-Watchdog/releases) page.
2. Double-click to run it — it starts quietly in the system tray (equalizer icon with a live state dot: green watching, amber ducking, rose paused by trigger, slate watchdog paused).
3. Left-click the tray icon to open **Quick Mixer**, middle-click to pause/resume the watchdog, or right-click for **Settings**, **Pause Watchdog**, **Snooze**, **Profiles**, **Theme**, and **Layout** switching.

> Settings are stored in `settings.json` next to `audio_watchdog.exe` (or `audio_watchdog.py` when running from source). Existing v2 `settings.json` files are loaded seamlessly with new `ui_theme` and `flyout_layout` defaults.

### Running from Source
1. Clone this repository.
2. Install dependencies:
   ```powershell
   pip install -r requirements.txt
   ```
3. Run the app:
   ```powershell
   python audio_watchdog.py
   ```

### Building the Executable
```powershell
pip install pyinstaller
pyinstaller audio_watchdog.spec --noconfirm --clean
```
The compiled executable will be created at `dist/audio_watchdog.exe`.

## Technologies Used

- Python 3
- `PySide6-Essentials` (Qt 6 native UI, custom `QPainter` widgets, animations, and `QSystemTrayIcon`)
- `pycaw` & `comtypes` (Windows Core Audio APIs & real-time peak meters)
- `winrt` (Windows Runtime Media Transport Controls / SMTC)
- `Pillow` (high-DPI anti-aliased tray icons & executable icon extraction)
