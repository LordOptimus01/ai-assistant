import ctypes
import datetime
import os
from pathlib import Path

PROJECTS_DIR = Path(r"D:\Projects")
SHOTS_DIR = Path.home() / "Pictures" / "Jarvis"

# Windows virtual key codes
KEYS = {
    "volume up": 0xAF, "volume down": 0xAE, "mute": 0xAD,
    "play pause": 0xB3, "next track": 0xB0, "previous track": 0xB1,
}
WIN, D = 0x5B, 0x44


def _tap(*codes: int) -> None:
    for code in codes:
        ctypes.windll.user32.keybd_event(code, 0, 0, 0)
    for code in reversed(codes):
        ctypes.windll.user32.keybd_event(code, 0, 2, 0)  # 2 = key released


def media_control(action: str) -> str:
    """Control the PC's volume or media playback.

    Args:
        action: One of: volume up, volume down, mute, play pause, next track, previous track
    """
    action = action.lower().strip()
    if action not in KEYS:
        return f"Unknown action. Use one of: {', '.join(KEYS)}"
    for _ in range(5 if action.startswith("volume") else 1):
        _tap(KEYS[action])
    return f"Done: {action}."


def take_screenshot() -> str:
    """Take a screenshot and save it in the Pictures folder."""
    from PIL import ImageGrab

    SHOTS_DIR.mkdir(parents=True, exist_ok=True)
    path = SHOTS_DIR / f"shot_{datetime.datetime.now():%Y%m%d_%H%M%S}.png"
    ImageGrab.grab().save(path)
    return "Screenshot saved in your Pictures, Jarvis folder."


def open_project(name: str) -> str:
    """Open one of the user's project folders.

    Args:
        name: Project folder name, for example ai assistant
    """
    def simple(text):
        return "".join(c for c in text.lower() if c.isalnum())

    folders = [p for p in PROJECTS_DIR.iterdir() if p.is_dir()]
    for folder in folders:
        if simple(folder.name) == simple(name):
            os.startfile(folder)
            return f"Opened {folder.name}."
    return "No such project. You have: " + ", ".join(p.name for p in folders)


def show_desktop() -> str:
    """Minimise all windows, or bring them back."""
    _tap(WIN, D)
    return "Toggled the desktop."


SKILLS = {f.__name__: f for f in (media_control, take_screenshot, open_project, show_desktop)}

# Spoken phrases that run directly, without asking the model
PHRASES = {
    **{key: key for key in KEYS},
    "unmute": "mute", "pause": "play pause", "play": "play pause",
    "next song": "next track", "previous song": "previous track",
}


def quick_skill(text: str):
    said = text.lower().strip(" .!")
    if said in PHRASES:
        return media_control(PHRASES[said])
    if said in ("take a screenshot", "take screenshot", "screenshot"):
        return take_screenshot()
    if said in ("show desktop", "minimize everything", "minimise everything"):
        return show_desktop()
    if said.startswith("open project "):
        return open_project(said[len("open project "):])
    return None
