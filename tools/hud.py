import asyncio
import ctypes
import os
import shutil
import subprocess
import threading
import time
import webbrowser
from pathlib import Path
from typing import Callable

import psutil
from aiohttp import web

try:
    from config import HUD_HOST as HOST, HUD_PORT as PORT
except ImportError:
    HOST = "127.0.0.1"
    PORT = 8765

HUD_HTML = Path(__file__).resolve().parent.parent / "ui" / "hud.html"
WINDOW_TITLE = "J.A.R.V.I.S"

GPU_WARN_TEMP = 85          # Alert threshold in Celsius
THERMAL_COOLDOWN_SEC = 180  # Minimum seconds between spoken thermal alerts

_loop: asyncio.AbstractEventLoop | None = None
_clients: set[web.WebSocketResponse] = set()
_started = False
_persona_mode = "jarvis"
_command_handler: Callable[[str], None] | None = None
_thermal_handler: Callable[[int], None] | None = None
_nvidia_smi_available = True
_last_thermal_alert = 0.0


def set_command_handler(handler: Callable[[str], None]) -> None:
    """Register a callback(text) invoked when a command is typed into the HUD command bar."""
    global _command_handler
    _command_handler = handler


def set_thermal_handler(handler: Callable[[int], None]) -> None:
    """Register an optional callback(temp_c) invoked when GPU temperature crosses GPU_WARN_TEMP."""
    global _thermal_handler
    _thermal_handler = handler


def _read_gpu_stats() -> dict[str, object] | None:
    """Query NVIDIA GPU temp, load, and VRAM cleanly with no console window flash."""
    global _nvidia_smi_available
    if not _nvidia_smi_available:
        return None
    try:
        res = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=temperature.gpu,utilization.gpu,memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=2,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode != 0 or not res.stdout.strip():
            return None
        parts = [p.strip() for p in res.stdout.strip().splitlines()[0].split(",")]
        if len(parts) < 4:
            return None
        temp = int(float(parts[0]))
        util = int(float(parts[1]))
        used_gb = float(parts[2]) / 1024.0
        total_gb = float(parts[3]) / 1024.0
        return {
            "gpu_temp_c": temp,
            "gpu_temp": f"{temp}°C",
            "gpu_util": f"{util}%",
            "gpu_vram": f"{used_gb:.1f}/{total_gb:.0f}G",
        }
    except FileNotFoundError:
        _nvidia_smi_available = False
        return None
    except Exception:
        return None


async def _index(_request):
    return web.FileResponse(
        HUD_HTML,
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


async def _dispatch_hud_command(text: str) -> None:
    cmd = text.strip()
    if not cmd:
        return
    low = cmd.lower()

    # Instant built-in persona shortcuts (work even in standby)
    if low in ("/doom", "/jarvis", "/shatter"):
        try:
            from tools.gestures import set_persona_mode
            mode = "shattered" if low == "/shatter" else low[1:]
            await asyncio.to_thread(set_persona_mode, mode)
        except Exception as err:
            log(f"Persona switch failed: {str(err)[:45]}")
        return

    if _command_handler is not None:
        try:
            await asyncio.to_thread(_command_handler, cmd)
        except Exception as err:
            log(f"HUD command error: {str(err)[:45]}")
            set_subtitle(f"Command error: {str(err)[:90]}")
    else:
        log(f"HUD input: {cmd[:40]} (no handler wired)")


async def _ws_handler(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    _clients.add(ws)
    try:
        await ws.send_json({"type": "persona", "mode": _persona_mode})
        async for msg in ws:
            if msg.type == web.WSMsgType.TEXT:
                try:
                    data = msg.json()
                except Exception:
                    continue
                if data.get("type") == "command":
                    text = str(data.get("text", "")).strip()
                    if text:
                        asyncio.create_task(_dispatch_hud_command(text))
    finally:
        _clients.discard(ws)
    return ws


async def _broadcast(payload: dict) -> None:
    dead = []
    for ws in list(_clients):
        try:
            await ws.send_json(payload)
        except Exception:
            dead.append(ws)
    for ws in dead:
        _clients.discard(ws)


async def _stats_loop() -> None:
    global _last_thermal_alert
    tick = 0
    cached_gpu = {"gpu_temp": "--°C", "gpu_util": "--%", "gpu_vram": "--", "gpu_temp_c": 0}

    while True:
        try:
            cpu = f"{psutil.cpu_percent(interval=None):.0f}%"
            ram = f"{psutil.virtual_memory().percent:.0f}%"
            battery = psutil.sensors_battery()
            bat = f"{battery.percent:.0f}%" if battery else "AC"

            # Poll nvidia-smi every 4 seconds (every 2nd tick) to keep overhead near zero
            if tick % 2 == 0:
                gpu = await asyncio.to_thread(_read_gpu_stats)
                if gpu:
                    cached_gpu = gpu
                    temp_c = int(gpu["gpu_temp_c"])
                    now = time.monotonic()
                    if temp_c >= GPU_WARN_TEMP and (now - _last_thermal_alert) >= THERMAL_COOLDOWN_SEC:
                        _last_thermal_alert = now
                        await _broadcast({"type": "thermal_alert", "temp": temp_c})
                        log(f"THERMAL ALERT: GPU hit {temp_c}°C!")
                        set_subtitle(f"THERMAL WARNING // GPU AT {temp_c}°C")
                        if _thermal_handler is not None:
                            threading.Thread(target=_thermal_handler, args=(temp_c,), daemon=True).start()
            tick += 1

            await _broadcast({
                "type": "stats",
                "cpu": cpu,
                "ram": ram,
                "bat": bat,
                "gpu_temp": cached_gpu["gpu_temp"],
                "gpu_temp_c": cached_gpu["gpu_temp_c"],
                "gpu_util": cached_gpu["gpu_util"],
                "gpu_vram": cached_gpu["gpu_vram"],
            })
        except Exception:
            pass
        await asyncio.sleep(2)


def _run_server() -> None:
    global _loop
    _loop = asyncio.new_event_loop()
    asyncio.set_event_loop(_loop)

    async def main():
        app = web.Application()
        app.router.add_get("/", _index)
        app.router.add_get("/ws", _ws_handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, HOST, PORT)
        await site.start()
        asyncio.create_task(_stats_loop())
        await asyncio.Future()

    try:
        _loop.run_until_complete(main())
    except OSError as err:
        print(f"  [HUD] Server failed on port {PORT}: {err}")


def _find_chromium() -> str | None:
    candidates = [
        shutil.which("chrome"),
        shutil.which("msedge"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ]
    for path in candidates:
        if path and Path(path).exists():
            return path
    return None


def start(open_window: bool = True) -> None:
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_run_server, daemon=True).start()
    time.sleep(0.35)
    if open_window:
        url = f"http://{HOST}:{PORT}"
        browser = _find_chromium()
        if browser:
            subprocess.Popen([browser, f"--app={url}", "--start-maximized"])
        else:
            webbrowser.open(url)


def _send(payload: dict) -> None:
    if _loop and _loop.is_running():
        asyncio.run_coroutine_threadsafe(_broadcast(payload), _loop)


def set_state(state: str) -> None:
    """state: 'idle', 'listening', 'thinking', or 'speaking'"""
    _send({"type": "state", "value": state})


def set_subtitle(text: str) -> None:
    _send({"type": "subtitle", "text": text})


def log(text: str) -> None:
    _send({"type": "log", "text": text})


def set_audio_level(level: float) -> None:
    _send({"type": "audio", "level": level})


def _sync_tray_persona(mode: str) -> None:
    try:
        from tools import tray
        if hasattr(tray, "set_persona"):
            tray.set_persona(mode)
    except Exception:
        pass


def handle_orb_event(event_name: str, payload: dict | None = None) -> None:
    """Thread-safe bridge from tools/gestures.py into ui/hud.html and tray.py."""
    global _persona_mode
    data = payload or {}

    if event_name == "orb_blast":
        _persona_mode = "shattered"
        _send({"type": "orb_blast"})
        log("SNAP DETECTED — CORE SHATTERED")
        set_subtitle("ORB SHATTERED // Show open palm & crush into fist to forge DOOM")
    elif event_name == "orb_converge":
        progress = max(0.0, min(1.0, float(data.get("progress", 0.0))))
        _send({"type": "orb_converge", "progress": progress})
    elif event_name == "doom_activate":
        _persona_mode = "doom"
        _send({"type": "doom_activate"})
        _send({"type": "persona", "mode": "doom"})
        log("DOOM PROTOCOL ENGAGED (EMERALD CORE)")
        set_subtitle("DOCTOR DOOM // LATVERIAN CORE ONLINE")
        _sync_tray_persona("doom")
    elif event_name == "jarvis_restore":
        _persona_mode = "jarvis"
        _send({"type": "jarvis_restore"})
        _send({"type": "persona", "mode": "jarvis"})
        log("J.A.R.V.I.S gold core restored")
        set_subtitle("J.A.R.V.I.S // ONLINE")
        _sync_tray_persona("jarvis")


def _close_hud_window() -> None:
    """Close only the dedicated J.A.R.V.I.S HUD window on Windows."""
    try:
        user32 = ctypes.windll.user32
        WM_CLOSE = 0x0010
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def callback(hwnd, _lparam):
            if user32.IsWindowVisible(hwnd):
                length = user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    buf = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buf, length + 1)
                    if buf.value == WINDOW_TITLE:
                        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            return True

        user32.EnumWindows(EnumWindowsProc(callback), 0)
    except Exception:
        pass


def close() -> None:
    _send({"type": "shutdown"})
    time.sleep(0.25)
    _close_hud_window()


def show() -> None:
    """Bring the J.A.R.V.I.S HUD window to the front, or reopen it if closed."""
    found = False
    try:
        user32 = ctypes.windll.user32
        SW_RESTORE = 9
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def callback(hwnd, _lparam):
            nonlocal found
            if user32.IsWindowVisible(hwnd):
                length = user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    buf = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buf, length + 1)
                    if buf.value == WINDOW_TITLE:
                        user32.ShowWindow(hwnd, SW_RESTORE)
                        user32.SetForegroundWindow(hwnd)
                        found = True
                        return False
            return True

        user32.EnumWindows(EnumWindowsProc(callback), 0)
    except Exception:
        pass

    if not found:
        url = f"http://{HOST}:{PORT}"
        browser = _find_chromium()
        if browser:
            subprocess.Popen([browser, f"--app={url}", "--start-maximized"])
        else:
            webbrowser.open(url)