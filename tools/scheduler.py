import datetime
import json
import re
import threading
import time
import uuid
from pathlib import Path

from tools import hud
from tools.more_tools import close_app, open_app
from tools.system_tools import open_website
from tools.voice import speak

try:
    import winsound
except ImportError:
    winsound = None

SCHEDULES_FILE = Path(__file__).resolve().parent.parent / "schedules.json"
_lock = threading.Lock()
_started = False


def _load_tasks() -> list[dict]:
    if not SCHEDULES_FILE.exists():
        return []
    try:
        data = json.loads(SCHEDULES_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError):
        return []


def _save_tasks(tasks: list[dict]) -> None:
    SCHEDULES_FILE.write_text(json.dumps(tasks, indent=2), encoding="utf-8")


def _play_chime() -> None:
    if not winsound:
        return
    try:
        winsound.Beep(880, 140)
        winsound.Beep(1175, 200)
    except Exception:
        pass


def _parse_run_time(at_time: str = "", minutes: float = 0.0) -> datetime.datetime:
    now = datetime.datetime.now()
    if minutes and float(minutes) > 0:
        return now + datetime.timedelta(minutes=float(minutes))

    raw = (at_time or "").strip()
    if not raw:
        raise ValueError("Provide either minutes (e.g. 15) or at_time (e.g. '19:30' or '7:30 PM').")

    # Full date + time
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %I:%M %p"):
        try:
            return datetime.datetime.strptime(raw.upper(), fmt)
        except ValueError:
            pass

    # Normalize compact inputs like "7pm" or "7:30pm"
    norm = re.sub(r"(?i)(\d)(am|pm)$", r"\1 \2", raw).upper()
    for fmt in ("%H:%M", "%I:%M %p", "%I %p"):
        try:
            parsed = datetime.datetime.strptime(norm, fmt)
            target = now.replace(hour=parsed.hour, minute=parsed.minute, second=0, microsecond=0)
            if target <= now:
                target += datetime.timedelta(days=1)
            return target
        except ValueError:
            pass

    raise ValueError(f"Could not understand time '{at_time}'. Use formats like '19:30' or '7:30 PM'.")


def _advance_repeat(run_at: datetime.datetime, repeat: str, now: datetime.datetime) -> datetime.datetime | None:
    if repeat == "hourly":
        while run_at <= now:
            run_at += datetime.timedelta(hours=1)
        return run_at
    if repeat == "daily":
        while run_at <= now:
            run_at += datetime.timedelta(days=1)
        return run_at
    return None


def _execute_task(task: dict) -> None:
    name = task.get("name", "Scheduled Task")
    kind = task.get("task_type", "reminder")
    target = task.get("target", "")

    print(f"\n  [Scheduler Triggered] {name} ({kind}: {target})")
    hud.log(f"Task fired: {name}")
    hud.set_subtitle(f"⏰ {name}: {target}")
    _play_chime()

    try:
        if kind == "open_website":
            open_website(target)
        elif kind == "open_app":
            open_app(target)
        elif kind == "close_app":
            close_app(target)
        else:
            speak(f"Sir, reminder: {target}")
    except Exception as err:
        print(f"  [Scheduler Error] {err}")
        hud.log(f"Task error: {str(err)[:45]}")


def _scheduler_loop() -> None:
    while True:
        due: list[dict] = []
        now = datetime.datetime.now()
        with _lock:
            tasks = _load_tasks()
            remaining = []
            changed = False
            for task in tasks:
                try:
                    run_at = datetime.datetime.fromisoformat(task["run_at"])
                except Exception:
                    changed = True
                    continue

                if run_at <= now:
                    due.append(task)
                    changed = True
                    next_time = _advance_repeat(run_at, task.get("repeat", "once"), now)
                    if next_time:
                        task["run_at"] = next_time.isoformat(timespec="seconds")
                        remaining.append(task)
                else:
                    remaining.append(task)

            if changed:
                _save_tasks(remaining)

        for task in due:
            threading.Thread(target=_execute_task, args=(task,), daemon=True).start()

        time.sleep(5)


def start() -> None:
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_scheduler_loop, daemon=True).start()
    count = len(_load_tasks())
    if count:
        hud.log(f"Scheduler loaded {count} saved task(s)")


def set_reminder(message: str, minutes: float = 0.0, at_time: str = "") -> str:
    """Set a persistent spoken & HUD reminder after a delay in minutes OR at a specific clock time.

    Args:
        message: What to remind the user about
        minutes: Optional delay in minutes from now (for example 15 or 0.5)
        at_time: Optional clock time such as '19:30' or '7:30 PM' (leave empty if using minutes)
    """
    return schedule_task(
        name=message[:40],
        task_type="reminder",
        target=message,
        at_time=at_time,
        minutes=minutes,
        repeat="once",
    )


def schedule_task(
    name: str,
    task_type: str,
    target: str,
    at_time: str = "",
    minutes: float = 0.0,
    repeat: str = "once",
) -> str:
    """Schedule a one-time or recurring task that survives restarts.

    Args:
        name: Short label for the task, for example 'Morning GitHub' or 'Drink Water'
        task_type: One of: reminder, open_website, open_app, close_app
        target: Reminder text, website URL, or app name depending on task_type
        at_time: Clock time such as '08:00' or '9:30 PM' (optional if minutes is set)
        minutes: Delay in minutes from now (optional if at_time is set)
        repeat: One of: once, hourly, daily
    """
    kind = task_type.lower().strip()
    if kind not in ("reminder", "open_website", "open_app", "close_app"):
        return "task_type must be one of: reminder, open_website, open_app, close_app."

    rep = repeat.lower().strip() or "once"
    if rep not in ("once", "hourly", "daily"):
        return "repeat must be one of: once, hourly, daily."

    try:
        run_at = _parse_run_time(at_time=at_time, minutes=minutes)
    except ValueError as err:
        return str(err)

    task_id = uuid.uuid4().hex[:6]
    entry = {
        "id": task_id,
        "name": name.strip() or target[:30],
        "task_type": kind,
        "target": target.strip(),
        "run_at": run_at.isoformat(timespec="seconds"),
        "repeat": rep,
    }
    with _lock:
        tasks = _load_tasks()
        tasks.append(entry)
        _save_tasks(tasks)

    when = run_at.strftime("%I:%M %p on %d %b")
    hud.log(f"Scheduled [{task_id}] {entry['name']} @ {when}")
    rep_note = f" ({rep})" if rep != "once" else ""
    return f"Scheduled '{entry['name']}' for {when}{rep_note}, Sir."


def list_scheduled_tasks() -> str:
    """List all upcoming reminders and scheduled tasks."""
    with _lock:
        tasks = _load_tasks()
    if not tasks:
        return "You have no scheduled tasks or reminders right now, Sir."

    lines = []
    for t in sorted(tasks, key=lambda x: x.get("run_at", "")):
        when = datetime.datetime.fromisoformat(t["run_at"]).strftime("%d %b %I:%M %p")
        rep = f", {t['repeat']}" if t.get("repeat", "once") != "once" else ""
        lines.append(f"[{t['id']}] {t['name']} ({t['task_type']}) at {when}{rep}")
    return "\n".join(lines)


def cancel_scheduled_task(identifier: str) -> str:
    """Cancel a scheduled task or reminder by its ID, name, or 'all'.

    Args:
        identifier: Task ID, part of the task name, or 'all' to clear everything
    """
    needle = identifier.lower().strip()
    with _lock:
        tasks = _load_tasks()
        if needle == "all":
            count = len(tasks)
            _save_tasks([])
            hud.log(f"Cleared {count} scheduled task(s)")
            return f"Cleared all {count} scheduled tasks, Sir."

        kept = [
            t for t in tasks
            if needle != t["id"].lower()
            and needle not in t["name"].lower()
            and needle not in t["target"].lower()
        ]
        removed = len(tasks) - len(kept)
        if removed:
            _save_tasks(kept)
            hud.log(f"Cancelled {removed} task(s)")
            return f"Cancelled {removed} matching scheduled task(s), Sir."
    return f"I couldn't find any scheduled task matching '{identifier}'."


SCHEDULER = {
    "set_reminder": set_reminder,
    "schedule_task": schedule_task,
    "list_scheduled_tasks": list_scheduled_tasks,
    "cancel_scheduled_task": cancel_scheduled_task,
}