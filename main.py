from ollama import chat
from tools.system_tools import get_pc_stats, get_current_time, open_website

MODEL = "qwen3.5:4b"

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

messages = [{"role": "system", "content": SYSTEM_PROMPT}]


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
        reply = run_turn(user_input)
        print(f"AI: {reply}\n")