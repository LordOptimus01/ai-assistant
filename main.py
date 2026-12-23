import json
import os
from tools.writer import WRITER
from tools.brain import ask_gemini, MODEL as GEMINI_MODEL
from tools.brain import ask_gemini
from tools.skills import SKILLS, quick_skill
from tools.wake import wait_for_wake_word
from tools.ears import listen
from tools.voice import speak
from pathlib import Path
from ollama import chat
from tools.more_tools import APPS, EXTRA_TOOLS
from tools.system_tools import get_pc_stats, get_current_time, open_website

MODEL = os.getenv("OLLAMA_MODEL", "qwen3.5:9b")

TOOLS = {
    "get_pc_stats": get_pc_stats,
    "get_current_time": get_current_time,
    "open_website": open_website,
}
TOOLS.update(EXTRA_TOOLS)
TOOLS.update(SKILLS)
TOOLS.update(WRITER)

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
    messages += json.loads(MEMORY_FILE.read_text(encoding="utf-8"))


def save_memory():
    history = messages[1:][-MAX_HISTORY:]
    # Start on a user message so tool results aren't left on their own
    while history and history[0]["role"] != "user":
        history.pop(0)
    messages[1:] = history
    data = [m if isinstance(m, dict) else m.model_dump(exclude_none=True) for m in history]
    MEMORY_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def run_turn(user_text: str) -> str:
    messages.append({"role": "user", "content": user_text})

    # Allow up to 4 tool calls in one turn (prevents infinite loops)
    for _ in range(4):
        response = chat(
            model=MODEL,
            messages=messages,
            tools=list(TOOLS.values()),
            think=False,  # Keeps replies fast; set True if you want deeper reasoning
            options={"temperature": 0.2},
        )
        messages.append(response.message)

        if not response.message.tool_calls:
            return response.message.content

        for call in response.message.tool_calls:
            name = call.function.name
            args = call.function.arguments or {}
            print(f"  [Tool] Running {name}({args})...")

            fn = TOOLS.get(name)
            try:
                result = fn(**args) if fn else f"Error: Unknown tool '{name}'"
            except Exception as err:
                result = f"Tool error: {err}"

            messages.append({
                "role": "tool",
                "tool_name": name,
                "content": str(result),
            })

    return "Hit max tool steps for this request."


if __name__ == "__main__":
    print(f"Assistant ready on {GEMINI_MODEL}. Say 'Bye Jarvis' to quit.\n")
    while True:
        if wait_for_wake_word() == "quit":
            speak("Bye Sir.")
            break
        speak("Yes Sir?")
        user_input = listen()
        if not user_input:
            continue
        print(f"You said: {user_input}")
        if user_input.lower() in ("exit", "quit"):
            break
        try:
            done = quick_skill(user_input) or quick_command(user_input)
        except Exception as err:
            done = f"Failed: {err}"
        if done:
            print(f"AI: {done}\n")
            speak(done)
            continue

        checkpoint = len(messages)
        try:
            reply = ask_gemini(user_input, messages, list(TOOLS.values()), SYSTEM_PROMPT)
        except Exception as err:
            print(f"  Gemini failed ({str(err)[:60]}). Using Ollama...")
            start = len(messages)
            reply = run_turn(user_input)
            messages[start:] = [
                {"role": "user", "content": user_input},
                {"role": "assistant", "content": reply},
            ]
        speak(reply)