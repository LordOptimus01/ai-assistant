import functools
import inspect
import json
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from dotenv import load_dotenv
from google import genai
from google.genai import types

from config import FALLBACK_MODEL, FAST_MODEL as MODEL

load_dotenv()
client = genai.Client()

HEAVY_MODEL = "gemini-4-hydrogen"
MAX_HISTORY = 24

# Local Ollama failover configuration (no extra packages required)
OLLAMA_URL = "http://localhost:11434"
OLLAMA_PREFERRED_MODELS = ("qwen3.5:9b", "qwen3.5:4b", "qwen3:8b", "llama3.2", "llama3.1")
OLLAMA_MAX_TOOL_ROUNDS = 4
OLLAMA_TIMEOUT_SEC = 90

BIG_WORDS = ("build", "create", "code", "website", "app", "design", "debug", "explain in detail")

_offline_mode = False
_cached_ollama_model: str | None = None


def is_offline_mode() -> bool:
    return _offline_mode


def set_offline_mode(enabled: bool) -> bool:
    global _offline_mode
    _offline_mode = bool(enabled)
    return _offline_mode


def _is_big(text: str) -> bool:
    return any(word in text.lower() for word in BIG_WORDS)


def pick_level(text: str) -> str:
    return "high" if _is_big(text) else "low"


def _logged(fn: Callable) -> Callable:
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        print(f"  [Tool] {fn.__name__}")
        return fn(*args, **kwargs)
    return wrapper


def _ollama_request(path: str, payload: dict | None = None, timeout: float = 5.0) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        f"{OLLAMA_URL}{path}",
        data=data,
        headers={"Content-Type": "application/json"} if data is not None else {},
        method="POST" if data is not None else "GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_ollama_model(refresh: bool = False) -> str | None:
    """Return the best installed local Ollama model, or None if Ollama is unreachable."""
    global _cached_ollama_model
    if _cached_ollama_model and not refresh:
        return _cached_ollama_model
    try:
        tags = _ollama_request("/api/tags", timeout=2.0)
        installed = [m.get("name", "") for m in tags.get("models", []) if m.get("name")]
        if not installed:
            return None
        for preferred in OLLAMA_PREFERRED_MODELS:
            for name in installed:
                if name == preferred or name.startswith(preferred + ":"):
                    _cached_ollama_model = name
                    return name
        _cached_ollama_model = installed[0]
        return _cached_ollama_model
    except Exception:
        return None


def ollama_available() -> bool:
    return get_ollama_model(refresh=True) is not None


def _py_type_to_json(annotation: Any) -> str:
    if annotation is int:
        return "integer"
    if annotation is float:
        return "number"
    if annotation is bool:
        return "boolean"
    return "string"


def _fn_to_ollama_tool(fn: Callable) -> dict[str, Any]:
    """Build an Ollama /api/chat JSON tool schema directly from a Python function signature."""
    sig = inspect.signature(fn)
    doc = (inspect.getdoc(fn) or "").strip()
    first_line = doc.splitlines()[0] if doc else f"Execute {fn.__name__}."
    properties: dict[str, dict[str, str]] = {}
    required: list[str] = []

    for param_name, param in sig.parameters.items():
        properties[param_name] = {
            "type": _py_type_to_json(param.annotation),
            "description": f"Parameter '{param_name}'",
        }
        if param.default is inspect.Parameter.empty:
            required.append(param_name)

    return {
        "type": "function",
        "function": {
            "name": fn.__name__,
            "description": doc[:500] if doc else first_line,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        },
    }


def _coerce_args(fn: Callable, raw_args: dict[str, Any]) -> dict[str, Any]:
    """Filter and cast local-model tool arguments safely to match the Python signature."""
    sig = inspect.signature(fn)
    clean: dict[str, Any] = {}
    for key, val in raw_args.items():
        if key not in sig.parameters:
            continue
        ann = sig.parameters[key].annotation
        try:
            if ann is int and not isinstance(val, bool):
                clean[key] = int(val)
            elif ann is float and not isinstance(val, bool):
                clean[key] = float(val)
            elif ann is bool:
                clean[key] = val if isinstance(val, bool) else str(val).lower() in ("true", "1", "yes")
            else:
                clean[key] = val
        except (ValueError, TypeError):
            clean[key] = val
    return clean


def ask_ollama(
    text: str,
    messages: list[dict[str, str]],
    tools: list[Callable],
    system_prompt: str,
) -> str:
    """Run a local Ollama chat turn with multi-step tool calling and history persistence."""
    model = get_ollama_model(refresh=True)
    if not model:
        raise RuntimeError("Local Ollama server is not running or has no models installed.")

    recent = [
        {"role": m["role"], "content": m["content"]}
        for m in messages
        if isinstance(m, dict) and m["role"] in ("user", "assistant") and m.get("content")
    ][-12:]
    while recent and recent[0]["role"] != "user":
        recent.pop(0)

    local_sys = (
        f"{system_prompt} "
        "You are running locally on Ollama. Be concise (1-3 sentences for normal queries). "
        "Use the provided tools whenever the user asks to perform a PC action."
    )
    chat_msgs: list[dict[str, Any]] = [{"role": "system", "content": local_sys}]
    chat_msgs.extend(recent)
    chat_msgs.append({"role": "user", "content": text})

    tool_map = {fn.__name__: _logged(fn) for fn in tools}
    tool_schemas = [_fn_to_ollama_tool(fn) for fn in tools]

    print(f"  [Local Ollama] Using {model}")
    reply = "Done."

    for _round in range(OLLAMA_MAX_TOOL_ROUNDS):
        payload: dict[str, Any] = {
            "model": model,
            "messages": chat_msgs,
            "stream": False,
            # Top-level think flag keeps qwen3.5 snappy for everyday commands
            "think": _is_big(text),
            "options": {"num_ctx": 8192, "temperature": 0.3},
        }
        if tool_schemas:
            payload["tools"] = tool_schemas

        resp = _ollama_request("/api/chat", payload=payload, timeout=OLLAMA_TIMEOUT_SEC)
        msg = resp.get("message", {})
        chat_msgs.append(msg)

        tool_calls = msg.get("tool_calls") or []
        if not tool_calls:
            reply = (msg.get("content") or "").strip() or "Done."
            break

        for tc in tool_calls:
            fn_info = tc.get("function") or {}
            fn_name = str(fn_info.get("name", ""))
            raw_args = fn_info.get("arguments") or {}
            if isinstance(raw_args, str):
                try:
                    raw_args = json.loads(raw_args)
                except json.JSONDecodeError:
                    raw_args = {}
            fn = tool_map.get(fn_name)
            try:
                if fn:
                    safe_args = _coerce_args(fn, raw_args if isinstance(raw_args, dict) else {})
                    res = str(fn(**safe_args))
                else:
                    res = f"Unknown tool: {fn_name}"
            except Exception as err:
                res = f"Tool error: {err}"

            if len(res) > 2500:
                res = res[:2500] + "\n...[truncated]"

            chat_msgs.append({
                "role": "tool",
                "tool_name": fn_name,
                "content": res,
            })
    else:
        reply = (chat_msgs[-1].get("content") or "Completed the requested actions.").strip()

    messages.append({"role": "user", "content": text})
    messages.append({"role": "assistant", "content": reply})
    return reply


def ask_gemini(text, messages, tools, system_prompt):
    if _offline_mode:
        return ask_ollama(text, messages, tools, system_prompt)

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

    reply = None
    last_err = None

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
            last_err = err
            if used:
                reply = str(last_result) if last_result else "I ran the task, but lost the connection before I could reply."
                break
            code = getattr(err, "code", None)
            busy = code in (429, 503) or any(c in str(err) for c in ("429", "503"))
            if busy and number < len(attempts) - 1:
                next_model = attempts[number + 1]
                print(f"  [{model} busy ({code or '429/503'}), switching to {next_model}...]")
                time.sleep(0.5)
                continue
            break

    if reply is None:
        if ollama_available():
            print(f"  [Cloud Gemini failed ({last_err}) -> failing over to local Ollama]")
            return ask_ollama(text, messages, tools, system_prompt)
        raise last_err

    messages.append({"role": "user", "content": text})
    messages.append({"role": "assistant", "content": reply})
    return reply