import functools
import time

from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()
client = genai.Client()
MODEL = "gemini-3.8-flash"
FALLBACK_MODEL = "gemini-3.5-flash-lite"
HEAVY_MODEL = "gemini-4-hydrogen"
MAX_HISTORY = 24

BIG_WORDS = ("build", "create", "code", "website", "app", "design", "debug", "explain in detail")


def _is_big(text: str) -> bool:
    return any(word in text.lower() for word in BIG_WORDS)


def pick_level(text: str) -> str:
    return "high" if _is_big(text) else "low"


def _logged(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        print(f"  [Tool] {fn.__name__}")
        return fn(*args, **kwargs)
    return wrapper


def ask_gemini(text, messages, tools, system_prompt):
    recent = [
        m for m in messages
        if isinstance(m, dict) and m["role"] in ("user", "assistant") and m.get("content")
    ][-MAX_HISTORY:]
    while recent and recent[0]["role"] != "user":
        recent.pop(0)
    history = [
        types.Content(
            role="user" if m["role"] == "user" else "model",
            parts=[types.Part(text=m["content"])],
        )
        for m in recent
    ]
    used = []
    last_result = None

    def track(fn):
        logged = _logged(fn)

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            nonlocal last_result
            used.append(fn.__name__)
            last_result = logged(*args, **kwargs)
            return last_result
        return wrapper

    attempts = (
        [HEAVY_MODEL, MODEL, FALLBACK_MODEL]
        if _is_big(text)
        else [MODEL, FALLBACK_MODEL]
    )

    for number, model in enumerate(attempts):
        try:
            chat = client.chats.create(
                model=model,
                history=history,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    tools=[track(t) for t in tools],
                    thinking_config=types.ThinkingConfig(thinking_level=pick_level(text)),
                ),
            )
            reply = chat.send_message(text).text or "Done."
            break
        except Exception as err:
            if used:
                reply = str(last_result) if last_result else "I ran the task, but lost the connection before I could reply."
                break
            code = getattr(err, "code", None)
            busy = code in (429, 503) or any(c in str(err) for c in ("429", "503"))
            if not busy or number == len(attempts) - 1:
                raise
            next_model = attempts[number + 1]
            print(f"  [{model} busy ({code or '429/503'}), switching to {next_model}...]")
            time.sleep(0.5)

    messages.append({"role": "user", "content": text})
    messages.append({"role": "assistant", "content": reply})
    return reply