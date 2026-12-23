import datetime
import html as html_lib
import json
import os
import re
import subprocess
import time
import webbrowser
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types

from tools import hud
from tools.brain import FALLBACK_MODEL, MODEL
from tools.more_tools import _find_pycharm

load_dotenv()

pro_client = genai.Client(http_options=types.HttpOptions(timeout=90_000))

ROOT_DIR = Path(__file__).resolve().parent.parent
FACTS_FILE = ROOT_DIR / "jarvis_memory.json"
PROJECTS_DIR = Path(r"D:\Projects")
RESEARCH_DIR = Path(r"D:\Projects\JarvisResearch")

ALLOWED_SCAFFOLD_EXTS = {
    ".py", ".html", ".css", ".js", ".ts", ".json", ".md", ".txt",
    ".yml", ".yaml", ".toml", ".sql", ".c", ".cpp", ".h", ".gitignore",
}


# ---------------- PERMANENT PERSONAL MEMORY ----------------

def _load_facts() -> dict[str, str]:
    if not FACTS_FILE.exists():
        return {}
    try:
        data = json.loads(FACTS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _save_facts(facts: dict[str, str]) -> None:
    FACTS_FILE.write_text(json.dumps(facts, indent=2, ensure_ascii=False), encoding="utf-8")


def get_memory_context() -> str:
    """Used by live_brain.py on session start so Jarvis remembers saved facts automatically."""
    facts = _load_facts()
    if not facts:
        return ""
    lines = [f"- {k}: {v}" for k, v in facts.items()]
    return "Saved personal facts about the user (remember these naturally):\n" + "\n".join(lines)


def remember_fact(key: str, value: str) -> str:
    """Permanently save a personal preference, goal, exam date, or fact across all future sessions.

    Use this whenever the user says 'remember that...', 'save my...', or shares an ongoing
    project detail, preference, or schedule they want you to know next time.

    Args:
        key: Short label for the fact, for example 'os_exam_date' or 'favorite_language'
        value: The detail to remember
    """
    clean_key = key.strip().lower().replace(" ", "_")
    clean_val = value.strip()
    if not clean_key or not clean_val:
        return "Please provide both what to remember and its value."

    facts = _load_facts()
    facts[clean_key] = clean_val
    _save_facts(facts)
    hud.log(f"Remembered: {clean_key}")
    return f"Saved to permanent memory, Sir: {clean_key} = {clean_val}."


def recall_facts(query: str = "") -> str:
    """Recall saved personal facts from Jarvis's permanent memory.

    Args:
        query: Optional keyword to filter memories; leave empty to list everything saved
    """
    facts = _load_facts()
    if not facts:
        return "I don't have any saved personal facts yet, Sir."

    needle = query.lower().strip()
    matched = {
        k: v for k, v in facts.items()
        if not needle or needle in k.lower() or needle in str(v).lower()
    }
    if not matched:
        return f"No saved memory matched '{query}'."
    return "\n".join(f"- {k}: {v}" for k, v in matched.items())


def forget_fact(key: str) -> str:
    """Delete a saved fact from Jarvis's permanent memory.

    Args:
        key: Exact or partial key name to forget
    """
    needle = key.lower().strip().replace(" ", "_")
    facts = _load_facts()
    removed = [k for k in list(facts) if needle == k.lower() or needle in k.lower()]
    if not removed:
        return f"I couldn't find any saved memory matching '{key}'."
    for k in removed:
        facts.pop(k, None)
    _save_facts(facts)
    hud.log(f"Forgot {len(removed)} memory item(s)")
    return f"Removed from memory: {', '.join(removed)}."


# ---------------- DEEP RESEARCH BRIEFINGS ----------------

def _extract_sources(response) -> list[tuple[str, str]]:
    sources: list[tuple[str, str]] = []
    seen: set[str] = set()
    candidates = getattr(response, "candidates", None) or []
    metadata = getattr(candidates[0], "grounding_metadata", None) if candidates else None
    chunks = getattr(metadata, "grounding_chunks", None) or []
    for chunk in chunks:
        web = getattr(chunk, "web", None)
        uri = getattr(web, "uri", None) if web else None
        if uri and uri not in seen:
            seen.add(uri)
            title = getattr(web, "title", None) or uri
            sources.append((title, uri))
    return sources[:8]


def _render_research_html(topic: str, body_html: str, sources: list[tuple[str, str]]) -> str:
    safe_topic = html_lib.escape(topic)
    stamp = datetime.datetime.now().strftime("%d %b %Y, %I:%M %p")
    src_items = "".join(
        f'<li><a href="{html_lib.escape(uri)}" target="_blank">{html_lib.escape(title)}</a></li>'
        for title, uri in sources
    ) or "<li>Generated from Gemini knowledge and search synthesis.</li>"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>J.A.R.V.I.S Research — {safe_topic}</title>
<style>
  :root {{ --bg:#070709; --card:#111116; --text:#f3efe6; --muted:#a9a192; --gold:#f5b942; --border:#2a2518; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:32px 20px 64px; background:var(--bg); color:var(--text); font-family:system-ui,-apple-system,Segoe UI,sans-serif; line-height:1.65; }}
  .wrap {{ max-width:900px; margin:0 auto; }}
  .top {{ display:flex; justify-content:space-between; align-items:center; gap:16px; border-bottom:1px solid var(--border); padding-bottom:18px; margin-bottom:24px; }}
  .badge {{ font-size:11px; letter-spacing:3px; color:var(--gold); text-transform:uppercase; }}
  h1 {{ margin:6px 0 4px; font-size:28px; color:#fff5db; }}
  .meta {{ color:var(--muted); font-size:13px; }}
  .btn {{ background:var(--gold); color:#111; border:none; border-radius:8px; padding:10px 16px; font-weight:700; cursor:pointer; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:14px; padding:26px 28px; margin-bottom:20px; }}
  h2 {{ color:var(--gold); font-size:19px; margin-top:24px; border-left:3px solid var(--gold); padding-left:10px; }}
  h2:first-child {{ margin-top:0; }}
  h3 {{ color:#ffe6a7; font-size:16px; }}
  ul, ol {{ padding-left:22px; }}
  li {{ margin:6px 0; }}
  table {{ width:100%; border-collapse:collapse; margin:14px 0; }}
  th, td {{ border:1px solid var(--border); padding:9px 12px; text-align:left; }}
  th {{ background:#1b170e; color:var(--gold); }}
  code {{ background:#1d1b16; color:#ffd77a; padding:2px 6px; border-radius:5px; }}
  pre {{ background:#141310; padding:14px; border-radius:10px; overflow-x:auto; border:1px solid var(--border); }}
  a {{ color:#ffd166; }}
  @media print {{
    body {{ background:#fff; color:#111; padding:0; }}
    .card {{ background:#fff; border:1px solid #ddd; }}
    h1, h2, h3 {{ color:#111; border-color:#444; }}
    .btn {{ display:none; }}
  }}
</style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <div>
      <div class="badge">J.A.R.V.I.S // DEEP RESEARCH BRIEFING</div>
      <h1>{safe_topic}</h1>
      <div class="meta">Generated on {stamp}</div>
    </div>
    <button class="btn" onclick="window.print()">Print / Save PDF</button>
  </div>
  <div class="card">{body_html}</div>
  <div class="card">
    <h2>Live Web Sources</h2>
    <ul>{src_items}</ul>
  </div>
</div>
</body>
</html>"""


def deep_research(topic: str, focus: str = "") -> str:
    """Run live Google Search research on a topic and generate a clean HTML briefing report.

    Use this when the user asks to research a topic deeply, compare technologies/products,
    or prepare a detailed technical briefing saved to disk.

    Args:
        topic: Subject to research, for example 'FastAPI vs Flask 2026' or 'RTX 5060 local LLMs'
        focus: Optional angle or specific questions to emphasize
    """
    hud.log(f"Researching: {topic[:32]}")
    hud.set_subtitle(f"Researching {topic}...")

    prompt = (
        f"Prepare a thorough, well-structured technical research briefing on: {topic}.\n"
        f"{('Special focus: ' + focus) if focus.strip() else ''}\n"
        "Include:\n"
        "1. Executive Summary (3-4 crisp bullet points)\n"
        "2. Key Findings & Deep Breakdown\n"
        "3. Comparison Table or Trade-offs (if applicable)\n"
        "4. Practical Recommendations / Next Steps\n"
        "Output ONLY clean semantic HTML fragments (using <h2>, <h3>, <p>, <ul>, <li>, <table>, <pre><code>). "
        "Do NOT include <html>, <head>, <body>, or markdown code fences."
    )

    body_html = ""
    sources: list[tuple[str, str]] = []
    last_err = None

    for idx, model in enumerate((MODEL, FALLBACK_MODEL)):
        try:
            cfg = types.GenerateContentConfig(
                tools=[types.Tool(google_search=types.GoogleSearch())],
                **(
                    {"thinking_config": types.ThinkingConfig(thinking_level="low")}
                    if model == MODEL
                    else {}
                ),
            )
            response = pro_client.models.generate_content(
                model=model,
                contents=prompt,
                config=cfg,
            )
            raw = (response.text or "").strip()
            fence = re.search(r"```(?:html)?\s*(.*?)```", raw, flags=re.IGNORECASE | re.DOTALL)
            body_html = fence.group(1).strip() if fence else raw
            sources = _extract_sources(response)
            if body_html:
                break
        except Exception as err:
            last_err = err
            print(f"  [Research {model} failed: {str(err)[:120]}]")
            if idx == 0:
                time.sleep(0.5)

    if not body_html:
        hud.log("Research failed")
        return f"Sorry Sir, deep research failed: {str(last_err)[:120]}"

    RESEARCH_DIR.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", topic.lower()).strip("_")[:36] or "briefing"
    path = RESEARCH_DIR / f"{datetime.datetime.now():%Y%m%d_%H%M%S}_{slug}.html"
    path.write_text(_render_research_html(topic, body_html, sources), encoding="utf-8")
    webbrowser.open(path.as_uri())

    hud.log(f"Research saved: {path.name}")
    hud.set_subtitle(f"Opened research briefing: {topic}")
    return f"Deep research briefing on '{topic}' is ready and open in your browser, Sir. Saved to {path}."


# ---------------- MULTI-FILE PROJECT SCAFFOLDER ----------------

def _safe_rel_path(project_dir: Path, rel_path: str) -> Path | None:
    rel = rel_path.strip().lstrip("/\\").replace("\\", "/")
    if not rel or ".." in rel.split("/"):
        return None
    full = (project_dir / rel).resolve()
    root = project_dir.resolve()
    if root not in full.parents:
        return None
    ext = full.suffix.lower() if full.suffix else full.name.lower()
    if ext not in ALLOWED_SCAFFOLD_EXTS:
        return None
    return full


def scaffold_project(
    project_name: str,
    stack: str,
    description: str,
    open_in_pycharm: bool = True,
) -> str:
    """Generate a complete multi-file software project folder inside D:\\Projects and open it in PyCharm.

    Use this when the user asks to create a real multi-file project (Python app, FastAPI/Flask API,
    multi-file HTML/CSS/JS app, CLI tool, or DSA practice repo) rather than a single index.html file.

    Args:
        project_name: Folder name inside D:\\Projects, for example 'expense_tracker'
        stack: Technology stack, for example 'python', 'fastapi', 'flask', or 'html_css_js'
        description: What the project should do and its key features
        open_in_pycharm: Whether to open the newly created folder in PyCharm automatically
    """
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", project_name.strip().lower()).strip("_")[:36] or "new_project"
    target_dir = PROJECTS_DIR / slug
    if target_dir.exists() and any(target_dir.iterdir()):
        target_dir = PROJECTS_DIR / f"{slug}_{datetime.datetime.now():%H%M%S}"

    hud.log(f"Scaffolding {target_dir.name} ({stack})...")
    hud.set_subtitle(f"Scaffolding project '{target_dir.name}'...")

    prompt = (
        f"Generate a clean, working multi-file starter project for stack '{stack}'.\n"
        f"Project name: {slug}\n"
        f"Description: {description}\n\n"
        "Requirements:\n"
        "- Create 3 to 7 clean, well-organized files (including README.md and requirements.txt if Python).\n"
        "- Every file must have complete, working, readable code — zero TODO placeholders.\n"
        "- Return ONLY valid JSON with this exact schema:\n"
        '{"files": [{"path": "relative/path.py", "content": "full file content"}], "run_hint": "short command to run it"}'
    )

    payload = None
    last_err = None
    for idx, model in enumerate((MODEL, FALLBACK_MODEL)):
        try:
            cfg = types.GenerateContentConfig(
                response_mime_type="application/json",
                **(
                    {"thinking_config": types.ThinkingConfig(thinking_level="low")}
                    if model == MODEL
                    else {}
                ),
            )
            response = pro_client.models.generate_content(
                model=model,
                contents=prompt,
                config=cfg,
            )
            raw = (response.text or "").strip()
            fence = re.search(r"```(?:json)?\s*(.*?)```", raw, flags=re.IGNORECASE | re.DOTALL)
            if fence:
                raw = fence.group(1).strip()
            data = json.loads(raw)
            if isinstance(data, dict) and isinstance(data.get("files"), list) and data["files"]:
                payload = data
                break
            raise ValueError("JSON missing non-empty 'files' list.")
        except Exception as err:
            last_err = err
            print(f"  [Scaffold {model} failed: {str(err)[:120]}]")
            if idx == 0:
                time.sleep(0.5)

    if not payload:
        hud.log("Scaffold failed")
        return f"Sorry Sir, I couldn't generate the project files: {str(last_err)[:120]}"

    target_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    for item in payload["files"]:
        if not isinstance(item, dict):
            continue
        rel = str(item.get("path", ""))
        content = str(item.get("content", ""))
        dest = _safe_rel_path(target_dir, rel)
        if not dest:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
        written.append(rel)

    if not written:
        return "Project generation produced no safe files to write."

    opened_with = "File Explorer"
    if open_in_pycharm:
        pycharm = _find_pycharm()
        if pycharm:
            try:
                subprocess.Popen([pycharm, str(target_dir)])
                opened_with = "PyCharm"
            except Exception:
                os.startfile(target_dir)
        else:
            os.startfile(target_dir)
    else:
        os.startfile(target_dir)

    run_hint = str(payload.get("run_hint", "")).strip()
    hud.log(f"Scaffolded {len(written)} files -> {target_dir.name}")
    hud.set_subtitle(f"Created {target_dir.name} ({len(written)} files)")
    hint_msg = f" Run hint: {run_hint}." if run_hint else ""
    return (
        f"Created project '{target_dir.name}' in {target_dir} with {len(written)} files "
        f"({', '.join(written[:5])}) and opened it in {opened_with}.{hint_msg}"
    )


PRO_TOOLS = {
    "remember_fact": remember_fact,
    "recall_facts": recall_facts,
    "forget_fact": forget_fact,
    "deep_research": deep_research,
    "scaffold_project": scaffold_project,
}