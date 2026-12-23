import json
import os
from pathlib import Path

from ollama import chat
from tools.system_tools import get_pc_stats, get_current_time, open_website

MODEL = os.getenv("OLLAMA_MODEL", "qwen3.5:9b")

TOOLS = {
    "get_pc_stats": get_pc_stats,
    "get_current_time": get_current_time,
    "open_website": open_website,
}

SYSTEM_PROMPT = (
    "You are a witty, slightly sarcastic personal desktop assistant. "
    "Use the provided tools whenever the user asks about their PC, the time, or opening a website. "
    "Keep your replies short and punchy."
)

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
    print(f"Assistant ready on {MODEL}. Type 'exit' to quit.\n")
    while True:
        user_input = input("You: ").strip()
        if not user_input:
            continue
        if user_input.lower() in ("exit", "quit"):
            break

        checkpoint = len(messages)
        try:
            reply = run_turn(user_input)
        except Exception as err:
            del messages[checkpoint:]
            print(f"Error: {err}. Is Ollama running and {MODEL} pulled?\n")
            continue
        save_memory()
        print(f"AI: {reply}\n")