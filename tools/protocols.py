import json
import re
import time
from pathlib import Path
from typing import Any, Callable

from tools import hud
from tools.logger import get_logger

log = get_logger("protocols")

BASE_DIR = Path(__file__).resolve().parent.parent
PROTOCOLS_PATH = BASE_DIR / "protocols.json"

_tool_registry: dict[str, Callable] = {}

DEFAULT_PROTOCOLS: dict[str, dict[str, Any]] = {
    "study": {
        "description": "Exam & deep study workspace: 65% brightness, NotebookLM, and 45-min focus mode.",
        "aliases": ["exam", "revision", "focus"],
        "steps": [
            {"tool": "set_brightness", "args": {"level": 65}},
            {"tool": "set_volume", "args": {"level": 45}},
            {"tool": "open_website", "args": {"url": "https://notebooklm.google.com"}},
            {"tool": "start_focus_mode", "args": {"minutes": 45, "label": "Study Protocol"}},
        ],
    },
    "dev": {
        "description": "Coding workspace: 80% brightness, PyCharm, and GitHub.",
        "aliases": ["coding", "code", "work"],
        "steps": [
            {"tool": "set_brightness", "args": {"level": 80}},
            {"tool": "set_volume", "args": {"level": 40}},
            {"tool": "open_app", "args": {"name": "pycharm"}},
            {"tool": "open_website", "args": {"url": "https://github.com"}},
        ],
    },
    "gaming": {
        "description": "Low-overhead gaming mode: stops webcam gestures, checks RAM hogs, and hides the HUD.",
        "aliases": ["stealth", "game", "fps"],
        "steps": [
            {"tool": "stop_gestures", "args": {}},
            {"tool": "top_resource_hogs", "args": {"metric": "ram", "count": 3}},
            {"tool": "hud_close", "args": {}},
        ],
    },
    "doom": {
        "description": "Latverian takeover: engages Doctor Doom emerald core, dims screen, and arms gestures.",
        "aliases": ["latveria", "lockdown"],
        "steps": [
            {"tool": "set_persona_mode", "args": {"mode": "doom"}},
            {"tool": "set_brightness", "args": {"level": 55}},
            {"tool": "set_volume", "args": {"level": 65}},
            {"tool": "start_gestures", "args": {"profile": "media"}},
        ],
    },
}


def bind_protocol_tools(tools_map: dict[str, Callable]) -> None:
    """Bind main.TOOLS (after safety gates) so protocols reuse every existing tool cleanly."""
    global _tool_registry
    _tool_registry = tools_map
    if not PROTOCOLS_PATH.exists():
        _save_protocols(DEFAULT_PROTOCOLS)


def _normalize_key(name: str) -> str:
    cleaned = name.strip().lower()
    cleaned = re.sub(r"\b(protocol|mode|routine)\b", "", cleaned)
    cleaned = re.sub(r"[^a-z0-9]+", "_", cleaned).strip("_")
    return cleaned


def _load_protocols() -> dict[str, dict[str, Any]]:
    if not PROTOCOLS_PATH.exists():
        _save_protocols(DEFAULT_PROTOCOLS)
        return json.loads(json.dumps(DEFAULT_PROTOCOLS))
    try:
        data = json.loads(PROTOCOLS_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception as err:
        log.warning("Could not parse protocols.json, using defaults: %s", err)
    return json.loads(json.dumps(DEFAULT_PROTOCOLS))


def _save_protocols(data: dict[str, dict[str, Any]]) -> None:
    PROTOCOLS_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _resolve_protocol(name: str, data: dict[str, dict[str, Any]]) -> tuple[str | None, dict[str, Any] | None]:
    key = _normalize_key(name)
    if not key:
        return None, None
    if key in data:
        return key, data[key]
    for pname, pcfg in data.items():
        aliases = [_normalize_key(a) for a in pcfg.get("aliases", [])]
        if key in aliases:
            return pname, pcfg
    return None, None


def run_protocol(name: str) -> str:
    """Execute a saved protocol step-by-step and return a concise status summary."""
    data = _load_protocols()
    key, proto = _resolve_protocol(name, data)
    if not key or not proto:
        available = ", ".join(sorted(data.keys()))
        return f"Protocol '{name}' not found. Available protocols: {available}."

    steps = proto.get("steps", [])
    if not steps:
        return f"Protocol '{key}' has no steps configured."

    hud.log(f"PROTOCOL ENGAGED: {key.upper()}")
    hud.set_subtitle(f"PROTOCOL // {key.upper()} ENGAGED")

    completed: list[str] = []
    warnings: list[str] = []

    for step in steps:
        tool_name = str(step.get("tool", "")).strip()
        args = step.get("args", {})
        if not isinstance(args, dict):
            args = {}

        try:
            if tool_name == "hud_close":
                hud.close()
                completed.append("HUD hidden")
            elif tool_name == "hud_show":
                hud.show()
                completed.append("HUD restored")
            elif tool_name == "wait":
                secs = min(10.0, max(0.1, float(args.get("seconds", 1.0))))
                time.sleep(secs)
                completed.append(f"waited {secs:.1f}s")
            elif tool_name == "protocol_control":
                warnings.append("skipped nested protocol call")
            else:
                fn = _tool_registry.get(tool_name)
                if not fn:
                    warnings.append(f"unknown tool '{tool_name}'")
                    continue
                res = str(fn(**args))
                short_res = res.splitlines()[0][:80]
                completed.append(f"{tool_name} ({short_res})")
                hud.log(f"[{key}] {tool_name} -> ok")
        except Exception as err:
            log.warning("Protocol '%s' step '%s' failed: %s", key, tool_name, err)
            warnings.append(f"{tool_name} failed: {err}")

    summary = f"Protocol '{key}' complete: {len(completed)}/{len(steps)} steps succeeded."
    if completed:
        summary += " Ran: " + "; ".join(completed[:4]) + "."
    if warnings:
        summary += " Notes: " + "; ".join(warnings[:2]) + "."
    return summary


def protocol_control(
    action: str,
    name: str = "",
    description: str = "",
    steps_json: str = "",
) -> str:
    """Run, list, create, or delete multi-step workspace Protocols stored in protocols.json.

    Args:
        action: One of: run, list, create, delete
        name: Protocol name (e.g., 'study', 'dev', 'gaming', 'doom', or a custom name)
        description: Short description when creating a new protocol
        steps_json: JSON array of steps when creating a protocol, e.g.
            '[{"tool": "set_brightness", "args": {"level": 60}}, {"tool": "open_app", "args": {"name": "pycharm"}}]'
    """
    act = action.strip().lower()
    data = _load_protocols()

    if act in ("list", "show"):
        lines = [f"- {k}: {v.get('description', 'Custom protocol')} ({len(v.get('steps', []))} steps)" for k, v in sorted(data.items())]
        return "Saved protocols:\n" + "\n".join(lines)

    if act in ("run", "start", "activate", "engage"):
        return run_protocol(name)

    if act in ("create", "save", "add", "update"):
        key = _normalize_key(name)
        if not key:
            return "Please provide a valid protocol name."
        if not steps_json.strip():
            return "Provide steps_json as a JSON list of {\"tool\": ..., \"args\": {...}} objects."
        try:
            steps = json.loads(steps_json)
            if not isinstance(steps, list) or not all(isinstance(s, dict) and "tool" in s for s in steps):
                return "steps_json must be a JSON array of objects, each containing a 'tool' key."
        except json.JSONDecodeError as err:
            return f"Invalid steps_json: {err}"

        clean_steps = [s for s in steps if s.get("tool") != "protocol_control"]
        data[key] = {
            "description": description.strip() or f"Custom {key} protocol.",
            "aliases": [],
            "steps": clean_steps,
        }
        _save_protocols(data)
        hud.log(f"Saved protocol: {key}")
        return f"Saved protocol '{key}' with {len(clean_steps)} steps. Say 'run {key} protocol' anytime."

    if act in ("delete", "remove"):
        key, _ = _resolve_protocol(name, data)
        if not key:
            return f"Protocol '{name}' not found."
        data.pop(key, None)
        _save_protocols(data)
        hud.log(f"Deleted protocol: {key}")
        return f"Deleted protocol '{key}'."

    return f"Unknown protocol_control action '{action}'. Use: run, list, create, or delete."


PROTOCOLS = {
    "protocol_control": protocol_control,
}