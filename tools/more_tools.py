import ast
import ctypes
import json
import operator
import os
import shutil
import subprocess
import threading
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

import psutil

NOTES_FILE = Path(__file__).resolve().parent.parent / "notes.txt"
HUD_WINDOW_TITLE = "J.A.R.V.I.S"
WM_CLOSE = 0x0010

# Only these apps can be opened. Add your own here (Windows).
APPS = {
    "chrome": "chrome",
    "notepad": "notepad",
    "calculator": "calc",
    "paint": "mspaint",
    "file explorer": "explorer",
    "task manager": "taskmgr",
    "vs code": "code",
    "pycharm": "pycharm64",
}

# Friendly app names mapped to Windows executable names for close_app
CLOSE_TARGETS = {
    "chrome": ("chrome.exe",),
    "google chrome": ("chrome.exe",),
    "edge": ("msedge.exe",),
    "microsoft edge": ("msedge.exe",),
    "notepad": ("notepad.exe",),
    "calculator": ("calculatorapp.exe", "calculator.exe"),
    "calc": ("calculatorapp.exe", "calculator.exe"),
    "paint": ("mspaint.exe",),
    "task manager": ("taskmgr.exe",),
    "vs code": ("code.exe",),
    "vscode": ("code.exe",),
    "pycharm": ("pycharm64.exe",),
    "spotify": ("spotify.exe",),
    "discord": ("discord.exe",),
    "whatsapp": ("whatsapp.exe",),
    "steam": ("steam.exe",),
    "vlc": ("vlc.exe",),
    "blender": ("blender.exe",),
    "word": ("winword.exe",),
    "excel": ("excel.exe",),
    "powerpoint": ("powerpnt.exe",),
}

# Never kill these processes
PROTECTED_PROCS = {
    "python.exe", "pythonw.exe", "explorer.exe", "dwm.exe", "csrss.exe",
    "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe", "svchost.exe",
    "smss.exe", "system", "registry", "applicationframehost.exe",
}
BROWSERS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe"}


def _find_pycharm():
    """PyCharm is often not on PATH, so look in the usual install folders."""
    for variable, pattern in (("ProgramFiles", "JetBrains/PyCharm*/bin/pycharm64.exe"),
                              ("LOCALAPPDATA", "Programs/PyCharm*/bin/pycharm64.exe")):
        root = os.environ.get(variable)
        found = sorted(Path(root).glob(pattern)) if root else []
        if found:
            return str(found[-1])
    return None


def open_app(name: str) -> str:
    """Open an app on the user's PC.

    Args:
        name: One of: chrome, notepad, calculator, paint, file explorer, task manager, vs code, pycharm
    """
    command = APPS.get(name.lower().strip())
    if not command:
        return f"Not allowed. Available apps: {', '.join(APPS)}"
    path = shutil.which(command)
    if not path and command == "pycharm64":
        path = _find_pycharm()
    try:
        os.startfile(path or command)
    except OSError as err:
        return f"FAILED to open {name}: {err}"
    return f"Opened {name}."


def close_app(name: str) -> str:
    """Close an open application window on the user's Windows PC.

    Use this when the user asks to close, quit, or shut down an app such as
    chrome, notepad, calculator, paint, file explorer, spotify, discord, vs code, etc.

    Args:
        name: Name of the app to close, for example notepad, chrome, or calculator
    """
    query = name.lower().strip()
    if not query:
        return "Please tell me which app to close."

    user32 = ctypes.windll.user32
    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    # Special safe handling for File Explorer folders (never kill explorer.exe itself)
    if query in ("file explorer", "explorer", "folder", "folders"):
        closed = 0

        def close_explorer_cb(hwnd, _lparam):
            nonlocal closed
            if user32.IsWindowVisible(hwnd):
                cls_buf = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(hwnd, cls_buf, 256)
                if cls_buf.value == "CabinetWClass":
                    user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
                    closed += 1
            return True

        user32.EnumWindows(EnumWindowsProc(close_explorer_cb), 0)
        return "Closed File Explorer." if closed else "File Explorer isn't open."

    target_exes = set(CLOSE_TARGETS.get(query, ()))
    if query.endswith(".exe"):
        target_exes.add(query)

    if target_exes & PROTECTED_PROCS:
        return f"I can't close {name} because it's a protected system process."

    closed_windows = 0

    def enum_cb(hwnd, _lparam):
        nonlocal closed_windows
        if not user32.IsWindowVisible(hwnd):
            return True

        length = user32.GetWindowTextLengthW(hwnd)
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value

        # Always keep the J.A.R.V.I.S HUD alive
        if title == HUD_WINDOW_TITLE:
            return True

        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        try:
            proc_name = psutil.Process(pid.value).name().lower()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return True

        matched = False
        if target_exes:
            if proc_name in target_exes:
                matched = True
            elif proc_name == "applicationframehost.exe" and query in title.lower():
                matched = True
        else:
            if proc_name not in PROTECTED_PROCS:
                if proc_name.removesuffix(".exe") == query:
                    matched = True
                elif title and query in title.lower() and proc_name not in BROWSERS:
                    matched = True
            elif proc_name == "applicationframehost.exe" and title and query in title.lower():
                matched = True

        if matched:
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            closed_windows += 1
        return True

    user32.EnumWindows(EnumWindowsProc(enum_cb), 0)
    if closed_windows:
        return f"Closed {name}."

    # Fallback for tray/background apps (skip browsers so we never kill the HUD process)
    closed_procs = 0
    if target_exes and not (target_exes & BROWSERS):
        my_pid = os.getpid()
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                pname = (proc.info["name"] or "").lower()
                if pname in target_exes and proc.info["pid"] != my_pid:
                    proc.terminate()
                    closed_procs += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

    if closed_procs:
        return f"Closed {name}."
    return f"I couldn't find an open {name} window to close."


def search_google(query: str) -> str:
    """Show Google search results in the browser.

    Args:
        query: What to search for
    """
    webbrowser.open("https://www.google.com/search?q=" + urllib.parse.quote_plus(query))
    return f"Opened Google results for '{query}'."


def search_youtube(query: str) -> str:
    """Show YouTube search results for a song or video in the browser.

    Args:
        query: Song or video to look for
    """
    webbrowser.open("https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(query))
    return f"Opened YouTube results for '{query}'."


def _fetch(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "ai-assistant/1.0"})
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.read().decode("utf-8")


def get_weather(city: str) -> str:
    """Get the current weather for a city.

    Args:
        city: City name, for example Pune
    """
    try:
        return _fetch(f"https://wttr.in/{urllib.parse.quote(city)}?format=3").strip()
    except Exception as err:
        return f"Sorry, I couldn't get the weather for {city}: {err}"


def wikipedia_summary(topic: str) -> str:
    """Look up a short factual summary of a person, place or thing on Wikipedia.

    Args:
        topic: Article title, for example Alan Turing
    """
    title = urllib.parse.quote(topic.strip().replace(" ", "_"), safe="")
    try:
        data = json.loads(_fetch(f"https://en.wikipedia.org/api/rest_v1/page/summary/{title}"))
        return data.get("extract") or "No summary found."
    except Exception as err:
        return f"Sorry, I couldn't look up {topic} on Wikipedia: {err}"


def add_note(text: str) -> str:
    """Save a note for the user.

    Args:
        text: The note to save
    """
    with NOTES_FILE.open("a", encoding="utf-8") as file:
        file.write(text.strip() + "\n")
    return "Note saved."


def read_notes() -> str:
    """Read all the user's saved notes."""
    if not NOTES_FILE.exists():
        return "No notes yet."
    return NOTES_FILE.read_text(encoding="utf-8") or "No notes yet."


def set_reminder(message: str, minutes: float) -> str:
    """Remind the user after some minutes. Works only while the assistant is running.

    Args:
        message: What to remind the user about
        minutes: How many minutes from now
    """
    minutes = float(minutes)
    if not 0 < minutes <= 1440:
        return "Minutes must be between 0 and 1440."
    timer = threading.Timer(minutes * 60, lambda: print(f"\n\aREMINDER: {message}\n"))
    timer.daemon = True
    timer.start()
    return f"Reminder set for {minutes:g} minutes from now."


OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
    ast.USub: operator.neg,
}


def calculate(expression: str) -> str:
    """Do arithmetic with + - * / % and brackets.

    Args:
        expression: For example (12 + 8) * 3
    """
    def solve(node):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in OPS:
            return OPS[type(node.op)](solve(node.left), solve(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in OPS:
            return OPS[type(node.op)](solve(node.operand))
        raise ValueError("Only basic arithmetic is supported")

    try:
        return str(solve(ast.parse(expression, mode="eval").body))
    except ZeroDivisionError:
        return "Sorry, I can't divide by zero."
    except Exception:
        return f"Sorry, I couldn't calculate '{expression}'."


def lock_pc() -> str:
    """Lock the Windows screen. Use only when the user asks to lock the PC."""
    subprocess.run(["rundll32.exe", "user32.dll,LockWorkStation"], check=True)
    return "PC locked."


EXTRA_TOOLS = {
    f.__name__: f
    for f in (
        open_app, close_app, search_google, search_youtube, get_weather,
        wikipedia_summary, add_note, read_notes, set_reminder, calculate, lock_pc,
    )
}