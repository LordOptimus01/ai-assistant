import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import psutil
import pyperclip

from tools import hud
from tools.voice import speak

try:
    import winsound
except ImportError:
    winsound = None

PROJECTS_DIR = Path(r"D:\Projects")
SEARCH_ROOTS = {
    "projects": PROJECTS_DIR,
    "desktop": Path.home() / "Desktop",
    "downloads": Path.home() / "Downloads",
    "documents": Path.home() / "Documents",
}

SKIP_DIRS = {
    ".git", ".venv", "venv", "__pycache__", "node_modules",
    ".idea", "build", "dist", "intermediate", "saved", "binaries",
}
READABLE_EXTS = {
    ".py", ".js", ".ts", ".html", ".css", ".json", ".txt",
    ".md", ".csv", ".log", ".yaml", ".yml", ".ini", ".cfg", ".c", ".cpp", ".h",
}
BLOCKED_EXTS = {".pem", ".key", ".pfx", ".p12"}

DOWNLOAD_CATEGORIES = {
    "Images": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico"},
    "Videos": {".mp4", ".mkv", ".mov", ".avi", ".webm"},
    "Audio": {".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a"},
    "Documents": {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".md", ".csv"},
    "Archives": {".zip", ".rar", ".7z", ".tar", ".gz"},
    "Installers": {".exe", ".msi", ".msix"},
    "Code": {".py", ".js", ".ts", ".html", ".css", ".json", ".c", ".cpp", ".java"},
}
TEMP_DOWNLOAD_EXTS = {".crdownload", ".part", ".tmp"}

_focus_timer: threading.Timer | None = None


def _chime(high: bool = True) -> None:
    if not winsound:
        return
    try:
        if high:
            winsound.Beep(784, 120)
            winsound.Beep(1046, 180)
        else:
            winsound.Beep(1046, 140)
            winsound.Beep(784, 140)
            winsound.Beep(1175, 220)
    except Exception:
        pass


def read_clipboard() -> str:
    """Read the text currently copied to the user's Windows clipboard.

    Use this whenever the user says 'check my clipboard', 'explain what I just copied',
    'fix this copied error', or 'summarize what I copied'.
    """
    try:
        text = (pyperclip.paste() or "").strip()
    except Exception as err:
        return f"Sorry Sir, I couldn't read the clipboard: {err}"

    if not text:
        return "Your clipboard is currently empty, Sir."
    hud.log(f"Read clipboard ({len(text)} chars)")
    if len(text) > 5000:
        return text[:5000] + "\n...[truncated]"
    return text


def copy_to_clipboard(text: str) -> str:
    """Copy text, code, or a drafted reply directly to the user's clipboard so they can paste it.

    Args:
        text: The exact text to place on the clipboard
    """
    try:
        pyperclip.copy(text)
    except Exception as err:
        return f"Sorry Sir, I couldn't copy to the clipboard: {err}"
    hud.log(f"Copied {len(text)} chars to clipboard")
    return "Copied to your clipboard, Sir. Ready to paste."


def set_brightness(level: int) -> str:
    """Set the laptop screen brightness percentage (0 to 100).

    Args:
        level: Target brightness percentage from 0 to 100, for example 60
    """
    try:
        val = max(0, min(100, int(level)))
        cmd = (
            "(Get-WmiObject -Namespace root/WMI "
            f"-Class WmiMonitorBrightnessMethods).WmiSetBrightness(1, {val})"
        )
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", cmd],
            capture_output=True,
            text=True,
            timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode != 0:
            err = (res.stderr or res.stdout).strip()[:100]
            return f"Couldn't change brightness: {err or 'display driver did not allow it.'}"
    except Exception as err:
        return f"Couldn't change brightness: {err}"

    hud.log(f"Brightness set to {val}%")
    return f"Brightness set to {val} percent, Sir."


def top_resource_hogs(metric: str = "ram", count: int = 5) -> str:
    """Check which apps are using the most RAM or CPU right now on the PC.

    Args:
        metric: Either 'ram' or 'cpu'
        count: How many top apps to report (1 to 10)
    """
    kind = metric.lower().strip()
    if kind not in ("ram", "cpu"):
        kind = "ram"
    limit = max(1, min(10, int(count)))

    totals: dict[str, float] = {}

    if kind == "cpu":
        procs = []
        for p in psutil.process_iter(["name"]):
            try:
                p.cpu_percent(None)
                procs.append(p)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        time.sleep(0.35)
        cores = psutil.cpu_count() or 1
        for p in procs:
            try:
                name = p.info["name"] or "unknown"
                if name.lower() in ("system idle process", "system"):
                    continue
                usage = p.cpu_percent(None) / cores
                totals[name] = totals.get(name, 0.0) + usage
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        ranked = sorted(totals.items(), key=lambda x: x[1], reverse=True)[:limit]
        lines = [f"{name}: {val:.1f}% CPU" for name, val in ranked if val > 0.1]
    else:
        for p in psutil.process_iter(["name", "memory_info"]):
            try:
                name = p.info["name"] or "unknown"
                mem = p.info["memory_info"]
                if not mem:
                    continue
                mb = mem.rss / (1024 * 1024)
                totals[name] = totals.get(name, 0.0) + mb
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        ranked = sorted(totals.items(), key=lambda x: x[1], reverse=True)[:limit]
        lines = [f"{name}: {val:.0f} MB" for name, val in ranked]

    hud.log(f"Checked top {kind.upper()} usage")
    return f"Top {kind.upper()} consumers:\n" + ("\n".join(lines) if lines else "No heavy processes detected.")


def find_files(query: str, location: str = "all") -> str:
    """Search for files by partial name across Projects, Desktop, Downloads, and Documents.

    Args:
        query: Part of the filename to search for, for example 'notes' or 'jarvis'
        location: One of: all, projects, desktop, downloads, documents
    """
    needle = query.lower().strip()
    if not needle:
        return "Please tell me what filename to search for."

    loc = location.lower().strip()
    roots = [SEARCH_ROOTS[loc]] if loc in SEARCH_ROOTS else list(SEARCH_ROOTS.values())

    matches: list[str] = []
    for base in roots:
        if not base.exists():
            continue
        for root, dirs, files in os.walk(base):
            rel_depth = len(Path(root).relative_to(base).parts)
            if rel_depth >= 4:
                dirs[:] = []
            else:
                dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS]

            for fname in files:
                if needle in fname.lower():
                    matches.append(str(Path(root) / fname))
                    if len(matches) >= 12:
                        break
            if len(matches) >= 12:
                break
        if len(matches) >= 12:
            break

    hud.log(f"File search '{query}': {len(matches)} hit(s)")
    if not matches:
        return f"No files matching '{query}' found in {loc}."
    return "Found:\n" + "\n".join(matches)


def read_file(path: str, max_lines: int = 120) -> str:
    """Read a local text or code file inside D:\\Projects or the user's home folder.

    Args:
        path: Full path to the file (use find_files first if you don't know the exact path)
        max_lines: Maximum number of lines to read (up to 250)
    """
    try:
        target = Path(path).expanduser().resolve()
    except Exception as err:
        return f"Invalid path: {err}"

    if not target.exists() or not target.is_file():
        return f"File not found: {path}"

    allowed_roots = (PROJECTS_DIR.resolve(), Path.home().resolve())
    if not any(target == r or r in target.parents for r in allowed_roots):
        return "For safety, I can only read files inside D:\\Projects or your user folders."

    lower_name = target.name.lower()
    if lower_name.startswith(".env") or target.suffix.lower() in BLOCKED_EXTS:
        return "For security, I won't read environment or private key files."

    if target.suffix.lower() not in READABLE_EXTS:
        return f"I can only read plain text or code files, not '{target.suffix}'."

    limit = max(10, min(250, int(max_lines)))
    try:
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception as err:
        return f"Couldn't read {target.name}: {err}"

    hud.log(f"Read {target.name} ({min(len(lines), limit)}/{len(lines)} lines)")
    body = "\n".join(lines[:limit])
    if len(lines) > limit:
        body += f"\n...[showing first {limit} of {len(lines)} lines]"
    return body or "(File is empty)"


def organize_downloads() -> str:
    """Sort loose files in the user's Downloads folder into clean category subfolders.

    Skips folders and in-progress browser downloads. Never overwrites existing files.
    """
    downloads = Path.home() / "Downloads"
    if not downloads.exists():
        return "Couldn't find your Downloads folder."

    moved: dict[str, int] = {}
    for item in list(downloads.iterdir()):
        if not item.is_file():
            continue
        if item.name.startswith(".") or item.name.lower() == "desktop.ini":
            continue
        ext = item.suffix.lower()
        if ext in TEMP_DOWNLOAD_EXTS:
            continue

        category = "Other"
        for cat, exts in DOWNLOAD_CATEGORIES.items():
            if ext in exts:
                category = cat
                break

        dest_dir = downloads / category
        dest_dir.mkdir(exist_ok=True)
        dest = dest_dir / item.name
        counter = 1
        while dest.exists():
            dest = dest_dir / f"{item.stem}_{counter}{item.suffix}"
            counter += 1

        try:
            shutil.move(str(item), str(dest))
            moved[category] = moved.get(category, 0) + 1
        except Exception:
            pass

    total = sum(moved.values())
    if not total:
        return "Your Downloads folder is already clean, Sir."

    summary = ", ".join(f"{cnt} {cat}" for cat, cnt in sorted(moved.items()))
    hud.log(f"Organized Downloads ({total} files)")
    return f"Sorted {total} files in Downloads: {summary}."


def start_focus_mode(minutes: int = 25, label: str = "Deep Work") -> str:
    """Start a timed focus or Pomodoro study session with HUD updates and an end chime.

    Args:
        minutes: Duration of the focus session in minutes (1 to 180)
        label: Short name for the session, for example 'OS Study' or 'Coding Sprint'
    """
    global _focus_timer
    mins = max(1, min(180, int(minutes)))
    title = label.strip() or "Deep Work"

    if _focus_timer and _focus_timer.is_alive():
        _focus_timer.cancel()

    def _on_complete() -> None:
        _chime(high=False)
        hud.log(f"Focus complete: {title}")
        hud.set_subtitle(f"Focus session '{title}' complete — time for a break, Sir.")
        speak(f"Sir, your {mins} minute {title} session is complete. Take a short break.")

    _focus_timer = threading.Timer(mins * 60, _on_complete)
    _focus_timer.daemon = True
    _focus_timer.start()

    _chime(high=True)
    hud.log(f"Focus started: {title} ({mins}m)")
    return f"Focus mode engaged for {mins} minutes on {title}, Sir. I'll notify you when time's up."


DAILY_TOOLS = {
    "read_clipboard": read_clipboard,
    "copy_to_clipboard": copy_to_clipboard,
    "set_brightness": set_brightness,
    "top_resource_hogs": top_resource_hogs,
    "find_files": find_files,
    "read_file": read_file,
    "organize_downloads": organize_downloads,
    "start_focus_mode": start_focus_mode,
}