import json

import os
import sys
from tools import tray
from tools.live_brain import is_mic_muted, toggle_mic_mute
from tools.os_tools import OS_TOOLS
from tools.safety import SAFETY_TOOLS, apply_safety_gates
from tools.pro_tools import PRO_TOOLS
from tools.study_tools import STUDY_TOOLS
from tools.daily_tools import DAILY_TOOLS
from tools.lecture_tools import LECTURE_TOOLS
from tools import scheduler
from tools.builder import BUILDER
from tools.scheduler import SCHEDULER
from tools.live_brain import LIVE_MODEL, run_live_session
from tools.vision import VISION
from tools.web_search import WEB_SEARCH
from pathlib import Path
from tools import hud
from tools.brain import ask_gemini, MODEL as GEMINI_MODEL
from tools.more_tools import APPS, EXTRA_TOOLS
from tools.skills import SKILLS, quick_skill
from tools.system_tools import get_pc_stats, get_current_time, open_website
from tools.wake import wait_for_wake_word
from tools.ears import listen
from tools.voice import speak
from tools.writer import WRITER

TOOLS = {
    "get_pc_stats": get_pc_stats,
    "get_current_time": get_current_time,
    "open_website": open_website,
}
TOOLS.update(EXTRA_TOOLS)
TOOLS.update(SKILLS)
TOOLS.update(WRITER)
TOOLS.update(VISION)
TOOLS.update(WEB_SEARCH)
TOOLS.update(BUILDER)
TOOLS.update(SCHEDULER)
TOOLS.update(DAILY_TOOLS)
TOOLS.update(PRO_TOOLS)
TOOLS.update(STUDY_TOOLS)
TOOLS.update(LECTURE_TOOLS)
TOOLS.update(OS_TOOLS)
TOOLS.update(SAFETY_TOOLS)
TOOLS = apply_safety_gates(TOOLS)

SYSTEM_PROMPT = (
    "You are a friendly desktop assistant. Light humour is fine, but never insult the user. "
    "To do something on the PC you must call a tool, every time, even if you did it before. "
    "Never say you did something unless a tool result in this turn confirms it. "
    "Do only what was asked. Keep replies to one or two sentences."
)

SITES = {
    "youtube": "https://youtube.com",
    "yt": "https://youtube.com",
    "google": "https://google.com",
    "github": "https://github.com",
}
SHORT_NAMES = {"calc": "calculator"}


def quick_command(text: str):
    """Handle simple 'open X' commands in code, so the model can't skip or change them."""
    target = text.lower().strip(" .!")
    if target.startswith("open "):
        target = target[5:].strip()
    elif target != "calc":
        return None
    target = SHORT_NAMES.get(target, target)
    if target in SITES:
        return open_website(SITES[target])
    if target in APPS:
        return TOOLS["open_app"](target)
    return None


MEMORY_FILE = Path(__file__).with_name("memory.json")
MAX_HISTORY = 30

messages = [{"role": "system", "content": SYSTEM_PROMPT}]
if MEMORY_FILE.exists():
    try:
        messages += json.loads(MEMORY_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as err:
        print(f"(Couldn't load memory, starting fresh: {err})")


def save_memory():
    history = messages[1:][-MAX_HISTORY:]
    # Start on a user message so replies aren't left on their own
    while history and history[0]["role"] != "user":
        history.pop(0)
    messages[1:] = history
    MEMORY_FILE.write_text(json.dumps(history, indent=2), encoding="utf-8")


if __name__ == "__main__":
    hud.start()
    scheduler.start()


    def _quit_from_tray() -> None:
        hud.close()
        tray.stop()
        os._exit(0)


    tray.start(
        on_show_hud=hud.show,
        on_toggle_mute=toggle_mic_mute,
        is_muted_fn=is_mic_muted,
        on_quit=_quit_from_tray,
    )
    hud.log(f"Core booted on {LIVE_MODEL}")
    print(f"Assistant ready on {LIVE_MODEL}. Say 'Hey Jarvis' to connect, or 'Bye Jarvis' to quit.\n")

    try:
        while True:
            hud.set_state("idle")
            hud.set_subtitle('Say "Hey Jarvis" to begin.')
            if wait_for_wake_word() == "quit":
                hud.set_state("speaking")
                hud.set_subtitle("Bye Sir.")
                speak("Bye Sir.")
                break

            try:
                action = run_live_session(TOOLS, SYSTEM_PROMPT)
            except Exception as err:
                print(f"Live session error: {err}\n")
                hud.log(f"Live error: {str(err)[:55]}")
                hud.set_state("speaking")
                hud.set_subtitle("Live link dropped, Sir.")
                speak("Live link dropped, Sir.")
                continue

            if action == "quit":
                break

    finally:
        tray.stop()
        hud.close()