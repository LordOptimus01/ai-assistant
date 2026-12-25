import asyncio
import ctypes
import os
import shutil
import subprocess
import threading
import time
import webbrowser
from pathlib import Path
from config import HUD_HOST as HOST
from config import HUD_PORT as PORT
import psutil
from aiohttp import web

HUD_HTML = Path(__file__).resolve().parent.parent / "ui" / "hud.html"
HOST = "127.0.0.1"
PORT = 8765
WINDOW_TITLE = "J.A.R.V.I.S"

_loop: asyncio.AbstractEventLoop | None = None
_clients: set[web.WebSocketResponse] = set()
_started = False
_persona_mode = "jarvis"

async def _index(_request):
    return web.FileResponse(HUD_HTML)


async def _ws_handler(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    _clients.add(ws)
    try:
        await ws.send_json({"type": "persona", "mode": _persona_mode})
        async for _ in ws:
            pass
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
    while True:
        try:
            cpu = f"{psutil.cpu_percent(interval=None):.0f}%"
            ram = f"{psutil.virtual_memory().percent:.0f}%"
            battery = psutil.sensors_battery()
            bat = f"{battery.percent:.0f}%" if battery else "AC"
            await _broadcast({"type": "stats", "cpu": cpu, "ram": ram, "bat": bat})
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