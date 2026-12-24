# J.A.R.V.I.S — Modular Local-First Python AI Assistant

A lightweight, pure-Python desktop assistant and automation toolkit designed for developers and students. Built around a modular plugin structure with real-time voice interaction, explicit safety confirmation gates, Windows OS/Git automation, and local media tooling.

## Key Features
- **Modular Tool Architecture (`tools/`):** Independent Python modules for live voice interaction (`live_brain.py`), HUD (`hud.py`), OS & Git automation (`os_tools.py`), scheduling (`scheduler.py`), and vision (`vision.py`).
- **Safety Confirmation Gates (`tools/safety.py`):** Intercepts disruptive commands (`lock_pc`, closing active IDEs/browsers, bulk task cancellations, and `git commit`) with a timed voice confirmation prompt before execution.
- **Native Desktop UX (`tools/tray.py`):** Runs silently via `pythonw.exe` with a Windows system tray controller for mic mute, HUD restore, and clean shutdown.
- **Local Educational Shorts Pipeline (`tools/shorts_factory.py`):** Automates vertical (9:16) educational animations using Manim, `edge-tts`, and FFmpeg without paid cloud video APIs.

## Project Structure
```text
ai-assistant/
├── main.py                  # Entry point, tool registry, and safety gate wiring
├── Launch_JARVIS.bat        # Silent launcher via pythonw.exe
├── requirements.txt
└── tools/
    ├── hud.py               # Desktop HUD WebSocket server & window controller
    ├── live_brain.py        # Real-time voice session & audio streaming
    ├── os_tools.py          # Windows volume/media, safe Python runner, Git helpers
    ├── safety.py            # Confirmation gate wrapper for risky actions
    ├── shorts_factory.py    # Manim + edge-tts + FFmpeg Shorts generator
    └── tray.py              # Windows system tray integration
