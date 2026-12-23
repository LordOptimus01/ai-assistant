import ast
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

NOTES_FILE = Path(__file__).resolve().parent.parent / "notes.txt"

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
        name: One of: notepad, calculator, paint, file explorer, task manager, vs code, pycharm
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
    for f in (open_app, search_google, search_youtube, get_weather, wikipedia_summary,
              add_note, read_notes, set_reminder, calculate, lock_pc)
}
