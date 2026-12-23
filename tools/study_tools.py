import datetime
import html as html_lib
import json
import re
import time
import webbrowser
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types

from tools import hud
from tools.brain import FALLBACK_MODEL, MODEL

load_dotenv()

study_client = genai.Client(http_options=types.HttpOptions(timeout=90_000))

STUDY_DIR = Path(r"D:\Projects\JarvisStudy")
NOTES_DIR = STUDY_DIR / "Notes"
VIVA_DIR = STUDY_DIR / "VivaReports"
PRACTICE_DIR = STUDY_DIR / "Practice"
VIVA_HISTORY_FILE = Path(__file__).resolve().parent.parent / "viva_history.json"


def _load_viva_history() -> list[dict]:
    if not VIVA_HISTORY_FILE.exists():
        return []
    try:
        data = json.loads(VIVA_HISTORY_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError):
        return []


def _save_viva_history(items: list[dict]) -> None:
    VIVA_HISTORY_FILE.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")


def _generate_fragment(prompt: str) -> str:
    last_err = None
    for idx, model in enumerate((MODEL, FALLBACK_MODEL)):
        try:
            cfg = (
                types.GenerateContentConfig(
                    thinking_config=types.ThinkingConfig(thinking_level="low")
                )
                if model == MODEL
                else types.GenerateContentConfig()
            )
            response = study_client.models.generate_content(
                model=model,
                contents=prompt,
                config=cfg,
            )
            raw = (response.text or "").strip()
            fence = re.search(r"```(?:html)?\s*(.*?)```", raw, flags=re.IGNORECASE | re.DOTALL)
            out = fence.group(1).strip() if fence else raw
            if out:
                return out
        except Exception as err:
            last_err = err
            print(f"  [Study {model} failed: {str(err)[:120]}]")
            if idx == 0:
                time.sleep(0.5)
    raise RuntimeError(f"Study generator failed: {str(last_err)[:120]}")


def _wrap_study_page(badge: str, title: str, subtitle: str, body_html: str) -> str:
    safe_title = html_lib.escape(title)
    safe_sub = html_lib.escape(subtitle)
    stamp = datetime.datetime.now().strftime("%d %b %Y, %I:%M %p")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>J.A.R.V.I.S Study — {safe_title}</title>
<style>
  :root {{ --bg:#070709; --card:#111116; --card2:#181611; --text:#f4f0e8; --muted:#aba292; --gold:#f5b942; --green:#4ade80; --border:#2b2517; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:30px 20px 64px; background:var(--bg); color:var(--text); font-family:system-ui,-apple-system,Segoe UI,sans-serif; line-height:1.65; }}
  .wrap {{ max-width:920px; margin:0 auto; }}
  .top {{ display:flex; justify-content:space-between; align-items:flex-start; gap:16px; border-bottom:1px solid var(--border); padding-bottom:18px; margin-bottom:24px; }}
  .badge {{ font-size:11px; letter-spacing:3px; color:var(--gold); text-transform:uppercase; }}
  h1 {{ margin:6px 0 4px; font-size:28px; color:#fff6df; }}
  .meta {{ color:var(--muted); font-size:13px; }}
  .btn {{ background:var(--gold); color:#111; border:none; border-radius:8px; padding:10px 16px; font-weight:700; cursor:pointer; white-space:nowrap; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:14px; padding:24px 28px; margin-bottom:18px; }}
  h2 {{ color:var(--gold); font-size:19px; margin:24px 0 10px; border-left:3px solid var(--gold); padding-left:10px; }}
  h2:first-child {{ margin-top:0; }}
  h3 {{ color:#ffe6a7; font-size:16px; margin:16px 0 6px; }}
  ul, ol {{ padding-left:22px; }}
  li {{ margin:6px 0; }}
  .keywords {{ display:flex; flex-wrap:wrap; gap:8px; margin:10px 0 14px; }}
  .kw {{ background:#221c0f; border:1px solid #4a3b1b; color:#ffd77a; padding:4px 11px; border-radius:999px; font-size:13px; font-weight:600; }}
  details {{ background:var(--card2); border:1px solid var(--border); border-radius:10px; padding:12px 16px; margin:10px 0; }}
  summary {{ cursor:pointer; font-weight:600; color:#ffe9b5; }}
  code {{ background:#1f1c14; color:#ffd77a; padding:2px 6px; border-radius:5px; font-family:Consolas,monospace; }}
  pre {{ background:#14130f; padding:14px; border-radius:10px; overflow-x:auto; border:1px solid var(--border); }}
  pre code {{ background:none; padding:0; }}
  table {{ width:100%; border-collapse:collapse; margin:14px 0; }}
  th, td {{ border:1px solid var(--border); padding:9px 12px; text-align:left; }}
  th {{ background:#1b170e; color:var(--gold); }}
  .score-box {{ font-size:34px; font-weight:800; color:var(--gold); margin:6px 0; }}
  @media print {{
    body {{ background:#fff; color:#111; padding:0; }}
    .card, details {{ background:#fff; border:1px solid #ccc; }}
    h1, h2, h3, summary, .score-box {{ color:#111; border-color:#444; }}
    .kw {{ background:#f3f3f3; color:#111; border-color:#999; }}
    .btn {{ display:none; }}
  }}
</style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <div>
      <div class="badge">{html_lib.escape(badge)}</div>
      <h1>{safe_title}</h1>
      <div class="meta">{safe_sub} &nbsp;|&nbsp; {stamp}</div>
    </div>
    <button class="btn" onclick="window.print()">Print / Save PDF</button>
  </div>
  <div class="card">{body_html}</div>
</div>
</body>
</html>"""


def prepare_study_notes(topic: str, style: str = "exam_notes", source_file: str = "") -> str:
    """Create high-yield, printable HTML study notes on any topic and open them in the browser.

    Use this when the user asks to prepare notes, make a cheat sheet, create a formula sheet,
    explain a chapter deeply with notes, or prepare viva questions for a subject.

    Args:
        topic: Subject or chapter name, for example 'Operating Systems Deadlocks' or 'Binary Search Trees'
        style: One of: exam_notes, cheat_sheet, feynman_explain, viva_prep
        source_file: Optional path to a local .txt/.md/.py syllabus or notes file to base the notes on
    """
    mode = style.lower().strip()
    if mode not in ("exam_notes", "cheat_sheet", "feynman_explain", "viva_prep"):
        mode = "exam_notes"

    source_context = ""
    if source_file.strip():
        p = Path(source_file).expanduser()
        if p.exists() and p.is_file() and p.suffix.lower() in (".txt", ".md", ".py", ".csv", ".json"):
            source_context = "\n\nReference material from user's file:\n" + p.read_text(
                encoding="utf-8", errors="replace"
            )[:6000]

    style_guides = {
        "exam_notes": (
            "Structure as high-yield university exam notes:\n"
            "1. High-Yield Keywords (inside <div class='keywords'><span class='kw'>...</span></div>)\n"
            "2. Core Concepts & Crisp Definitions\n"
            "3. Formulas, Diagrams (clean ASCII in <pre>), or Python Examples where relevant\n"
            "4. Mark-Weighted Exam Answers (clearly labeled 2-Mark, 5-Mark, and 8-Mark structured answers)\n"
            "5. 5 Likely Viva Questions using <details><summary>Question</summary><p>Answer</p></details>"
        ),
        "cheat_sheet": (
            "Structure as an ultra-dense 1-page last-night revision cheat sheet:\n"
            "1. High-Yield Keywords (<div class='keywords'><span class='kw'>...</span></div>)\n"
            "2. Quick Comparison Tables & Key Formulas\n"
            "3. Short Memory Tricks / Mnemonics & Common Exam Traps\n"
            "4. Compact Python / Algorithm Templates (if CS/technical)"
        ),
        "feynman_explain": (
            "Explain from first principles like a brilliant tutor:\n"
            "1. Simple Intuition & Real-World Analogy\n"
            "2. Step-by-Step Worked Example (with Python code if applicable)\n"
            "3. Why It Matters & Where Students Usually Mess Up\n"
            "4. Self-Check Questions (<details><summary>...</summary>...</details>)"
        ),
        "viva_prep": (
            "Create a focused oral viva preparation guide:\n"
            "1. Must-Know 1-Sentence Definitions & Keywords\n"
            "2. 12 Rapid-Fire Viva Questions (Easy -> Hard -> Tricky Follow-ups) using <details><summary>Q</summary><p>Model answer</p></details>\n"
            "3. How to Answer When You Get Stuck"
        ),
    }

    hud.log(f"Preparing {mode}: {topic[:28]}")
    hud.set_subtitle(f"Preparing study notes on {topic}...")

    prompt = (
        f"Topic: {topic}\n"
        f"{style_guides[mode]}{source_context}\n\n"
        "Prefer Python for any code examples unless the topic specifically requires another language.\n"
        "Output ONLY clean HTML fragments (<h2>, <h3>, <p>, <ul>, <table>, <pre><code>, <div class='keywords'>, <details>). "
        "No <html>, <head>, <body>, or markdown fences."
    )

    try:
        body_html = _generate_fragment(prompt)
    except Exception as err:
        hud.log("Study notes failed")
        return f"Sorry Sir, I couldn't prepare those notes: {err}"

    NOTES_DIR.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", topic.lower()).strip("_")[:36] or "notes"
    path = NOTES_DIR / f"{datetime.datetime.now():%Y%m%d_%H%M%S}_{slug}.html"
    page = _wrap_study_page(
        badge=f"J.A.R.V.I.S // STUDY PARTNER ({mode.replace('_', ' ').upper()})",
        title=topic,
        subtitle=f"Style: {mode.replace('_', ' ').title()}",
        body_html=body_html,
    )
    path.write_text(page, encoding="utf-8")
    webbrowser.open(path.as_uri())

    hud.log(f"Notes ready: {path.name}")
    hud.set_subtitle(f"Study notes ready: {topic}")
    return f"Prepared your {mode.replace('_', ' ')} on '{topic}' and opened them in Chrome, Sir. Saved to {path}."


def start_viva(topic: str, num_questions: int = 5, difficulty: str = "medium") -> str:
    """Start an interactive live oral viva exam on any topic.

    Use this whenever the user asks you to take their viva, quiz them orally, or test their
    understanding of a chapter or concept.

    Args:
        topic: Subject or chapter for the viva, for example 'OS Process Scheduling' or 'Stacks and Queues'
        num_questions: Number of viva questions to ask (3 to 15)
        difficulty: One of: easy, medium, hard, exam
    """
    count = max(3, min(15, int(num_questions)))
    diff = difficulty.lower().strip()
    if diff not in ("easy", "medium", "hard", "exam"):
        diff = "medium"

    hud.log(f"Viva started: {topic} ({count}Q, {diff})")
    hud.set_subtitle(f"VIVA MODE // {topic} ({count} Questions)")

    prompt = (
        f"Create a concise internal oral-examiner rubric for a {count}-question {diff}-level viva on: {topic}.\n"
        "For each numbered question (1 to N), list:\n"
        "- Question (clear, spoken-friendly)\n"
        "- Key terms the student MUST mention\n"
        "- One sharp follow-up probe if they answer well or vaguely\n"
        "Keep it compact plain text (no HTML, no markdown tables)."
    )

    try:
        rubric = _generate_fragment(prompt)
    except Exception:
        rubric = f"Ask {count} progressive {diff}-level conceptual and practical questions on {topic}."

    return (
        f"VIVA SESSION ACTIVE — Topic: {topic} | Questions: {count} | Difficulty: {diff}.\n\n"
        "EXAMINER RULES FOR YOU (J.A.R.V.I.S):\n"
        "1. Ask ONLY ONE question at a time. Never list all questions together.\n"
        "2. Wait for the user's spoken answer before moving on.\n"
        "3. Evaluate concisely: tell them what they got right, correct any gap, and optionally ask 1 brief follow-up probe.\n"
        "4. If the user is stuck, give a small hint instead of immediately dumping the full answer.\n"
        "5. Keep track of their score out of 10, strong concepts, and weak concepts.\n"
        "6. After the final question (or if the user says 'end viva'), give a crisp spoken summary AND call save_viva_report.\n\n"
        f"QUESTION PLAN:\n{rubric}\n\n"
        "Begin now by briefly welcoming Sir to the viva and asking Question 1."
    )


def save_viva_report(
    topic: str,
    score: int,
    max_score: int,
    strengths: str,
    weak_areas: str,
    revision_plan: str,
) -> str:
    """Save a completed oral viva's score and feedback to history and open a clean scorecard.

    Call this automatically at the end of a viva session after evaluating the user's answers.

    Args:
        topic: Topic that was tested in the viva
        score: Points earned by the user (for example 8)
        max_score: Maximum possible points (for example 10)
        strengths: Concepts the user explained well
        weak_areas: Gaps, missed keywords, or topics needing revision
        revision_plan: Concrete 2-3 step next revision actions
    """
    entry = {
        "date": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "topic": topic.strip(),
        "score": int(score),
        "max_score": max(1, int(max_score)),
        "strengths": strengths.strip(),
        "weak_areas": weak_areas.strip(),
        "revision_plan": revision_plan.strip(),
    }
    history = _load_viva_history()
    history.append(entry)
    _save_viva_history(history[-50:])

    pct = round((entry["score"] / entry["max_score"]) * 100)
    body = f"""
      <div class="score-box">{entry['score']} / {entry['max_score']} ({pct}%)</div>
      <h2>Strengths</h2>
      <p>{html_lib.escape(entry['strengths'])}</p>
      <h2>Weak Areas &amp; Missed Keywords</h2>
      <p>{html_lib.escape(entry['weak_areas'])}</p>
      <h2>Recommended Revision Plan</h2>
      <p>{html_lib.escape(entry['revision_plan'])}</p>
    """
    VIVA_DIR.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", topic.lower()).strip("_")[:32] or "viva"
    path = VIVA_DIR / f"{datetime.datetime.now():%Y%m%d_%H%M%S}_{slug}.html"
    page = _wrap_study_page(
        badge="J.A.R.V.I.S // ORAL VIVA SCORECARD",
        title=f"Viva Report: {topic}",
        subtitle=f"Recorded Score: {entry['score']}/{entry['max_score']}",
        body_html=body,
    )
    path.write_text(page, encoding="utf-8")
    webbrowser.open(path.as_uri())

    hud.log(f"Viva saved: {topic} ({entry['score']}/{entry['max_score']})")
    hud.set_subtitle(f"Viva complete: {entry['score']}/{entry['max_score']} on {topic}")
    return f"Saved your viva scorecard ({entry['score']}/{entry['max_score']}) and opened it in Chrome, Sir."


def get_study_progress() -> str:
    """Review past viva scores, recurring weak areas, and recently created study notes.

    Use this when the user asks how their prep is going, what their weak topics are,
    or what they should revise next.
    """
    history = _load_viva_history()
    notes = sorted(NOTES_DIR.glob("*.html"), reverse=True)[:5] if NOTES_DIR.exists() else []

    parts = []
    if history:
        recent = history[-6:]
        lines = [
            f"- {h['date']} | {h['topic']}: {h['score']}/{h['max_score']} (Weak: {h['weak_areas'][:80]})"
            for h in recent
        ]
        parts.append("Recent Viva Sessions:\n" + "\n".join(lines))
    else:
        parts.append("No viva sessions recorded yet.")

    if notes:
        parts.append("Recent Study Notes:\n" + "\n".join(f"- {n.name}" for n in notes))

    return "\n\n".join(parts)


def create_practice_problems(topic: str, count: int = 5, language: str = "python") -> str:
    """Create an interactive HTML practice problem sheet with hidden hints and solutions.

    Args:
        topic: Topic to practice, for example 'Linked Lists', 'K-Maps', or 'CPU Scheduling Numericals'
        count: Number of problems (3 to 10)
        language: Preferred programming language if coding problems apply (default: python)
    """
    n = max(3, min(10, int(count)))
    hud.log(f"Building {n} practice problems: {topic[:24]}")
    hud.set_subtitle(f"Generating practice sheet: {topic}...")

    prompt = (
        f"Create {n} progressive practice problems (Easy -> Medium -> Exam-Level) on: {topic}.\n"
        f"For any coding problems, write clean {language} solutions.\n"
        "For EACH problem, output:\n"
        "- <h3>Problem X (Difficulty)</h3> followed by the problem statement in <p>\n"
        "- <details><summary>Hint</summary><p>Short hint</p></details>\n"
        "- <details><summary>Full Solution</summary>Step-by-step explanation and/or <pre><code>...</code></pre></details>\n"
        "Output ONLY clean HTML fragments. No <html>, <head>, <body>, or markdown fences."
    )

    try:
        body_html = _generate_fragment(prompt)
    except Exception as err:
        hud.log("Practice sheet failed")
        return f"Sorry Sir, I couldn't create the practice sheet: {err}"

    PRACTICE_DIR.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", topic.lower()).strip("_")[:34] or "practice"
    path = PRACTICE_DIR / f"{datetime.datetime.now():%Y%m%d_%H%M%S}_{slug}.html"
    page = _wrap_study_page(
        badge="J.A.R.V.I.S // PRACTICE WORKSHEET",
        title=f"Practice Drill: {topic}",
        subtitle=f"{n} Progressive Problems ({language.title()})",
        body_html=body_html,
    )
    path.write_text(page, encoding="utf-8")
    webbrowser.open(path.as_uri())

    hud.log(f"Practice sheet ready: {path.name}")
    return f"Created {n} practice problems on '{topic}' with hidden hints and solutions, opened in Chrome, Sir."


STUDY_TOOLS = {
    "prepare_study_notes": prepare_study_notes,
    "start_viva": start_viva,
    "save_viva_report": save_viva_report,
    "get_study_progress": get_study_progress,
    "create_practice_problems": create_practice_problems,
}