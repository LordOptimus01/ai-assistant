import ctypes
import functools
import time
from pathlib import Path
from typing import Callable

from tools import hud
from tools.logger import get_logger

log = get_logger("safety")

# Apps where closing accidentally could lose unsaved work
RISKY_CLOSE_APPS = {
    "pycharm", "pycharm64", "vs code", "vscode", "code", "blender",
    "chrome", "google chrome", "edge", "microsoft edge",
    "word", "excel", "powerpoint", "davinci resolve", "unreal editor",
}

# Win32 MessageBoxW flags
_MB_YESNO = 0x00000004
_MB_ICONWARNING = 0x00000030
_MB_DEFBUTTON2 = 0x00000100   # Default highlight on "No"
_MB_SETFOREGROUND = 0x00010000
_MB_TOPMOST = 0x00040000
_IDYES = 6

RECENT_SCRIPT_SECONDS = 600  # Flag scripts created/edited in the last 10 min


def _windows_confirm_dialog(title: str, message: str) -> bool:
    """Native Windows Yes/No popup that the AI model cannot invoke or bypass."""
    flags = _MB_YESNO | _MB_ICONWARNING | _MB_DEFBUTTON2 | _MB_SETFOREGROUND | _MB_TOPMOST
    result = ctypes.windll.user32.MessageBoxW(None, message, title, flags)
    return result == _IDYES


# Dependency-injectable so pytest can test gates without blocking on a GUI popup
ConfirmFn = Callable[[str, str], bool]


def _inspect_script_warning(script_arg: str) -> str:
    """Warn clearly if a script is newly generated or inside JarvisBuilds."""
    try:
        p = Path(script_arg).expanduser().resolve(strict=False)
        warnings = []
        if "jarvisbuilds" in str(p).lower():
            warnings.append("Located in JarvisBuilds (AI-generated output).")
        if p.exists():
            age = time.time() - p.stat().st_mtime
            if age < RECENT_SCRIPT_SECONDS:
                warnings.append(f"Recently created/modified ({int(age)}s ago).")
        return ("\n\nWARNING: " + " ".join(warnings)) if warnings else ""
    except Exception:
        return ""


def apply_safety_gates(tools_map: dict, confirm_fn: ConfirmFn | None = None) -> dict:
    """Wrap destructive or code-executing tools with mandatory human-only confirmation."""
    ask = confirm_fn or _windows_confirm_dialog
    guarded = dict(tools_map)

    def _gate(name: str, prompt_builder):
        orig = guarded.get(name)
        if not orig:
            return

        @functools.wraps(orig)
        def wrapper(*args, **kwargs):
            action_title, details = prompt_builder(*args, **kwargs)
            hud.log(f"Awaiting human approval: {action_title}")
            hud.set_subtitle(f"APPROVAL NEEDED // {action_title}")
            log.warning("Confirmation requested: %s | %s", action_title, details)

            approved = ask(
                "J.A.R.V.I.S — Confirm Action",
                f"Allow J.A.R.V.I.S to run this action?\n\n{action_title}\n\n{details}\n\nClick YES only if you explicitly requested this.",
            )
            if not approved:
                log.info("User denied action: %s", action_title)
                hud.log(f"Denied: {action_title}")
                hud.set_subtitle("Action cancelled by user.")
                return f"Cancelled: the user clicked No and denied '{action_title}'."

            log.info("User approved action: %s", action_title)
            return orig(*args, **kwargs)

        guarded[name] = wrapper

    _gate(
        "run_python_script",
        lambda *a, **k: (
            "Run Python Script",
            f"Script: {k.get('script_path') or (a[0] if a else '<unknown>')}\n"
            f"Args: {k.get('args', a[1] if len(a) > 1 else '') or '(none)'}"
            f"{_inspect_script_warning(str(k.get('script_path') or (a[0] if a else '')))}",
        ),
    )
    _gate("lock_pc", lambda *a, **k: ("Lock Windows PC", "This will immediately lock your Windows session."))
    _gate(
        "organize_downloads",
        lambda *a, **k: ("Sort Downloads Folder", "This will move files inside your Downloads folder into subfolders."),
    )
    _gate(
        "git_commit",
        lambda *a, **k: (
            "Git Commit",
            f"Project: {k.get('project', 'ai-assistant')}\n"
            f"Message: {k.get('message') or (a[0] if a else '')}",
        ),
    )

    if "close_app" in guarded:
        orig_close = guarded["close_app"]

        @functools.wraps(orig_close)
        def safe_close(*args, **kwargs):
            app_name = str(kwargs.get("name") or (args[0] if args else "")).lower().strip()
            if app_name in RISKY_CLOSE_APPS:
                approved = ask(
                    "J.A.R.V.I.S — Confirm Close App",
                    f"Close '{app_name}'?\n\nUnsaved work or open tabs may be lost.",
                )
                if not approved:
                    log.info("User denied closing %s", app_name)
                    return f"Cancelled: the user chose not to close '{app_name}'."
            return orig_close(*args, **kwargs)

        guarded["close_app"] = safe_close

    if "cancel_scheduled_task" in guarded:
        orig_cancel = guarded["cancel_scheduled_task"]

        @functools.wraps(orig_cancel)
        def safe_cancel(*args, **kwargs):
            ident = str(kwargs.get("identifier") or (args[0] if args else "")).lower().strip()
            if ident == "all":
                approved = ask(
                    "J.A.R.V.I.S — Confirm Clear Reminders",
                    "Delete ALL scheduled reminders and timers?",
                )
                if not approved:
                    return "Cancelled: kept your scheduled tasks."
            return orig_cancel(*args, **kwargs)

        guarded["cancel_scheduled_task"] = safe_cancel

    return guarded


# Intentionally empty: the model must NEVER have a tool to self-approve actions.
SAFETY_TOOLS: dict = {}