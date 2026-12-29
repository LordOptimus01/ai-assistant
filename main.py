import json
import os
import sys
import threading
from tools.mouse_ctrl import MOUSE_CTRL
from pathlib import Path
from tools.hololab import HOLOLAB, open_hololab
from tools.protocols import PROTOCOLS, bind_protocol_tools, run_protocol
from tools import hud, scheduler, tray
from tools.brain import (
    MODEL as GEMINI_MODEL,
    ask_gemini,
    get_ollama_model,
    is_offline_mode,
    ollama_available,
    set_offline_mode,
)
from tools.builder import BUILDER
from tools.daily_tools import DAILY_TOOLS
from tools.ears import listen
from tools.gestures import GESTURES, register_orb_listener, stop_gestures
from tools.lecture_tools import LECTURE_TOOLS
from tools.live_brain import (
    LIVE_MODEL,
    is_mic_muted,
    run_live_session,
    send_text_to_live,
    toggle_mic_mute,
)
from tools.logger import setup_logging
from tools.more_tools import APPS, EXTRA_TOOLS
from tools.os_tools import OS_TOOLS
from tools.pro_tools import PRO_TOOLS
from tools.router import build_live_tools
from tools.safety import apply_safety_gates
from tools.scheduler import SCHEDULER
from tools.skills import SKILLS, quick_skill
from tools.study_tools import STUDY_TOOLS
from tools.system_tools import get_current_time, get_pc_stats, open_website
from tools.vision import VISION
from tools.voice import speak
from tools.wake import wait_for_wake_word
from tools.web_search import WEB_SEARCH
from tools.writer import WRITER

log = setup_logging()


def _register_tools(registry: dict, new_tools: dict, source: str) -> None:
    for name, fn in new_tools.items():
        if name in registry:
            log.warning("Duplicate tool '%s' overwritten by %s — merge or delete one!", name, source)
        registry[name] = fn


TOOLS = {
    "get_pc_stats": get_pc_stats,
    "get_current_time": get_current_time,
    "open_website": open_website,
}
_register_tools(TOOLS, EXTRA_TOOLS, "more_tools")
_register_tools(TOOLS, WRITER, "writer")
_register_tools(TOOLS, VISION, "vision")
_register_tools(TOOLS, WEB_SEARCH, "web_search")
_register_tools(TOOLS, PRO_TOOLS, "pro_tools")
_register_tools(TOOLS, DAILY_TOOLS, "daily_tools")
_register_tools(TOOLS, STUDY_TOOLS, "study_tools")
_register_tools(TOOLS, LECTURE_TOOLS, "lecture_tools")
_register_tools(TOOLS, BUILDER, "builder")
_register_tools(TOOLS, SCHEDULER, "scheduler")
_register_tools(TOOLS, OS_TOOLS, "os_tools")
_register_tools(TOOLS, GESTURES, "gestures")
_register_tools(TOOLS, PROTOCOLS, "protocols")
_register_tools(TOOLS, HOLOLAB, "hololab")
_register_tools(TOOLS, MOUSE_CTRL, "mouse_ctrl")

TOOLS = apply_safety_gates(TOOLS)
bind_protocol_tools(TOOLS)
LIVE_TOOLS = build_live_tools(TOOLS)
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


_hud_cmd_lock = threading.Lock()


def _handle_hud_command(text: str) -> None:
    """Route commands typed in the HUD: Live session when active & unmuted, silent text mode otherwise."""
    low = text.lower()
    if low == "/mute":
        toggle_mic_mute()
        return

    if low == "/offline":
        model = get_ollama_model(refresh=True)
        if not model:
            hud.set_subtitle("Ollama is not running on localhost:11434.")
            return
        set_offline_mode(True)
        hud.log(f"OFFLINE MODE LOCKED -> {model}")
        hud.set_subtitle(f"OFFLINE MODE // Local GPU ({model})")
        return

    if low == "/online":
        set_offline_mode(False)
        hud.log(f"ONLINE MODE RESTORED -> {LIVE_MODEL}")
        hud.set_subtitle("ONLINE MODE // Cloud Gemini Live active")
        return

    if low.startswith("/protocol "):
        proto_name = text[10:].strip()
        res = run_protocol(proto_name)
        hud.set_subtitle(res)
        return

    if low in ("/hololab", "/holo"):
        res = open_hololab()
        hud.set_subtitle(res)
        return

    quick = quick_command(text)

    quick = quick_command(text)
    if quick:
        hud.set_subtitle(quick)
        hud.log(f"Quick: {text[:36]}")
        return

    if not is_offline_mode() and not is_mic_muted() and send_text_to_live(text):
        hud.log("Sent command to Live session")
        return

    # Silent execution (standby or mic muted — zero voice output)
    with _hud_cmd_lock:
        hud.set_state("thinking")
        hud.set_subtitle(f"Thinking silently: {text[:70]}...")
        try:
            reply = ask_gemini(text, messages, list(LIVE_TOOLS.values()), SYSTEM_PROMPT)
            save_memory()
            hud.set_subtitle(reply)
            hud.log(f"Silent reply: {reply[:42]}")
        except Exception as err:
            hud.set_subtitle(f"Silent error: {str(err)[:90]}")
            hud.log(f"Silent error: {str(err)[:45]}")
        finally:
            hud.set_state("idle")


def _handle_thermal_alert(temp_c: int) -> None:
    """Speak a brief thermal alert in Jarvis or Doom voice when GPU crosses 85°C."""
    if send_text_to_live(
        f"[THERMAL ALERT] The laptop GPU just reached {temp_c} degrees Celsius. "
        "Give a crisp one-sentence warning to check cooling or heavy apps."
    ):
        return
    speak(f"Warning: GPU temperature just hit {temp_c} degrees Celsius. Check your cooling.")


if __name__ == "__main__":
    log.info("Starting J.A.R.V.I.S...")
    from tools.single_instance import acquire_single_instance

    if not acquire_single_instance():
        log.info("Another J.A.R.V.I.S instance is already running — focusing existing HUD and exiting.")
        hud.show()
        sys.exit(0)

    hud.start()
    register_orb_listener(hud.handle_orb_event)
    hud.set_command_handler(_handle_hud_command)
    hud.set_thermal_handler(_handle_thermal_alert)
    scheduler.start()

    def _quit_from_tray() -> None:
        stop_gestures()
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
                action = run_live_session(LIVE_TOOLS, SYSTEM_PROMPT)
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
        stop_gestures()
        tray.stop()
        hud.close()