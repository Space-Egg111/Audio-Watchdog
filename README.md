# Audio Watchdog

Audio Watchdog is a lightweight Windows system tray utility that automatically manages your audio streams in real time. Whether you want to pause your music while watching a video, smoothly duck its volume during a call or notification, or adjust app volumes from a keyboard-friendly floating mixer, Audio Watchdog handles it quietly in the background.

## Features

- **Automatic Ducking & Pausing:**
  - **Main Source:** The primary music or media app you want to control (e.g., `spotify.exe`).
  - **Pause Trigger:** Pauses your Main Source when the app plays audio (via Windows SMTC) and resumes when it stops.
  - **Duck Trigger:** Smoothly fades your Main Source down to a global or per-app ducking level while the trigger app is active.
  - **Ignore:** Skips the app completely for ducking, pausing, and auto-capping.
- **Quick Mixer Flyout:** Toggle a floating **Obsidian Studio** volume mixer anchored above the system tray (default hotkey: `Ctrl+Shift+Z`). Includes Master and per-app sliders, live peak meters, mute toggles, role cycling, pinned launch volumes, mouse-wheel volume control (`Shift` for 1% fine steps), and full keyboard navigation (`↑↓`, `←→`, `M` Mute, `P` Pin, `R` Role, `Esc`).
- **Configurable Global Hotkeys:** Manage all global shortcuts from the **Hotkeys** tab in Settings with instant live reload (no restart required), duplicate detection, and conflict warnings:
  - **Open Quick Mixer** (default: `Ctrl+Shift+Z`)
  - **Pause / Resume Watchdog** (default: unbound)
  - **Snooze Active Trigger** (default: unbound)
  - **Toggle Mic Guard** (default: unbound)
- **Pause Watchdog & Session-Only Snooze:**
  - **Pause Watchdog:** Temporarily halts automatic ducking, pausing, and auto-capping while smoothly restoring any ducked/paused Main Source. Shows a distinct muted-slate tray icon state.
  - **Snooze Trigger:** Temporarily ignores the currently active trigger app for the current session without modifying `app_roles` in `settings.json`.
  - Both controls are clickable from the **Quick Mixer Flyout**, **Settings → Behavior**, and the **system tray menu** — no hotkeys required.
- **Profiles & Smart Controls:**
  - Multiple switchable profiles with independent Main Source, default role, grace period, fade speed, and per-app ducking levels.
  - **Auto-Cap & Pinned Start Volumes:** Automatically caps loud newly launched apps (never your Main Source) or restores pinned per-app launch volumes.
  - **Ignored Processes:** Manage apps excluded from auto-capping and default trigger rules, with an option to hide them from Quick Mixer.
  - **Mic Guard:** Periodically keeps active microphone capture endpoints at 100% (toggleable via hotkey).
  - **Event History:** Live in-memory ring buffer logging duck/pause transitions, auto-caps, snoozes, watchdog pauses, mic guard actions, and hotkey changes.
- **Multi-Session & Graceful Handling:** Reliable peak detection across apps that spawn multiple audio sessions (such as Chrome and Spotify), smart grace periods, manual volume adjustment detection, and atomic `settings.json` saves.

## Installation

### Using the Executable
1. Download `audio_watchdog.exe` from the [Releases](https://github.com/Space-Egg111/Audio-Watchdog/releases) page.
2. Double-click to run it — it starts quietly in the system tray (equalizer icon with a live state dot: green watching, amber ducking, rose paused by trigger, slate watchdog paused).
3. Left-click or right-click the tray icon to open **Quick Mixer**, **Settings**, **Pause Watchdog**, **Snooze**, or switch **Profiles**.

> Settings are stored in `settings.json` next to `audio_watchdog.exe` (or `audio_watchdog.py` when running from source).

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
pyinstaller --noconfirm audio_watchdog.spec
```
The compiled executable will be created at `dist/audio_watchdog.exe`.

## Technologies Used

- Python 3
- `customtkinter` (Obsidian Studio UI & Quick Mixer flyout)
- `pycaw` & `comtypes` (Windows Core Audio APIs & peak meters)
- `winrt` (Windows Runtime Media Transport Controls / SMTC)
- `pystray` & `Pillow` (System tray integration & high-DPI state icon rendering)
