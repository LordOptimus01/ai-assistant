import functools
import threading
import time

from tools import hud

CONFIRM_TTL_SECONDS = 45

# Apps where closing accidentally could lose open tabs or unsaved work
RISKY_CLOSE_APPS = {
    "pycharm", "vs code", "vscode", "blender",
    "chrome", "google chrome", "edge", "microsoft edge",
    "word", "excel", "powerpoint",
}

_lock = threading.Lock()
_pending: dict | None = None


def _stage(label: str, fn, args, kwargs) -> str:
    global _pending
    with _lock:
        _pending = {
            "label": label,
            "fn": fn,
            "args": args,
            "kwargs": kwargs,
            "expires": time.time() + CONFIRM_TTL_SECONDS,
        }
    hud.log(f"Confirm required: {label}")
    hud.set_subtitle(f"Confirm: {label}? (Say 'yes' or 'cancel')")
    return (
        f"CONFIRMATION REQUIRED: '{label}' has NOT been executed yet. "
        "Ask the user briefly if they are sure they want to proceed. "
        "If they confirm yes, call confirm_pending_action. If they decline, call cancel_pending_action."
    )


def confirm_pending_action() -> str:
    """Execute the single risky action that Jarvis just asked the user to confirm."""
    global _pending
    with _lock:
        item = _pending
        _pending = None

    if not item:
        return "There is no pending action waiting for confirmation, Sir."
    if time.time() > item["expires"]:
        return f"The confirmation window for '{item['label']}' expired. Ask again if you still want to run it."

    hud.log(f"Confirmed: {item['label']}")
    return item["fn"](*item["args"], **item["kwargs"])


def cancel_pending_action() -> str:
    """Cancel the pending action waiting for confirmation."""
    global _pending
    with _lock:
        item = _pending
        _pending = None

    if not item:
        return "Nothing was pending, Sir."
    hud.log(f"Cancelled: {item['label']}")
    hud.set_subtitle("Action cancelled.")
    return f"Cancelled '{item['label']}', Sir."


def apply_safety_gates(tools_map: dict) -> dict:
    """Return a copy of tools_map with confirmation prompts wrapping disruptive actions."""
    guarded = dict(tools_map)

    def _wrap_always(name: str, label_fn):
        orig = guarded.get(name)
        if not orig:
            return

        @functools.wraps(orig)
        def wrapper(*args, **kwargs):
            return _stage(label_fn(*args, **kwargs), orig, args, kwargs)

        guarded[name] = wrapper

    _wrap_always("lock_pc", lambda *a, **k: "Lock Windows PC")
    _wrap_always("organize_downloads", lambda *a, **k: "Sort Downloads folder into subfolders")
    _wrap_always(
        "git_commit",
        lambda *a, **k: f"Commit all changes in {k.get('project', 'ai-assistant')} as '{(k.get('message') or (a[0] if a else 'checkpoint'))}'",
    )

    if "close_app" in guarded:
        orig_close = guarded["close_app"]

        @functools.wraps(orig_close)
        def safe_close(*args, **kwargs):
            app_name = str(kwargs.get("name") or (args[0] if args else "")).lower().strip()
            if app_name in RISKY_CLOSE_APPS:
                return _stage(f"Close {app_name}", orig_close, args, kwargs)
            return orig_close(*args, **kwargs)

        guarded["close_app"] = safe_close

    if "cancel_scheduled_task" in guarded:
        orig_cancel = guarded["cancel_scheduled_task"]

        @functools.wraps(orig_cancel)
        def safe_cancel(*args, **kwargs):
            ident = str(kwargs.get("identifier") or (args[0] if args else "")).lower().strip()
            if ident == "all":
                return _stage("Cancel ALL scheduled tasks", orig_cancel, args, kwargs)
            return orig_cancel(*args, **kwargs)

        guarded["cancel_scheduled_task"] = safe_cancel

    return guarded


SAFETY_TOOLS = {
    "confirm_pending_action": confirm_pending_action,
    "cancel_pending_action": cancel_pending_action,
}