import datetime
import re
import time
import webbrowser
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types

from tools import hud
from tools.brain import FALLBACK_MODEL, HEAVY_MODEL, MODEL

load_dotenv()

# Dedicated client with a 90s timeout (milliseconds) so builds never hang forever
builder_client = genai.Client(http_options=types.HttpOptions(timeout=90_000))

OUTPUT_DIR = Path(r"D:\Projects\JarvisBuilds")
LAST_BUILD_POINTER = OUTPUT_DIR / ".last_build.txt"

# Track models that hit their daily quota so we don't keep retrying them all day
_exhausted_models: set[str] = set()

PROMPTS = {
    "3d_game": (
        "Build a complete, genuinely fun, playable 3D browser game inside ONE self-contained index.html file.\n"
        "Technical requirements:\n"
        "- Load Three.js via classic script tag: <script src=\"https://unpkg.com/three@0.160.0/build/three.min.js\"></script> "
        "(do NOT use ES module imports so it works reliably when opened directly via file://).\n"
        "- Rich 3D visuals: directional + ambient lighting, dynamic sky/fog, polished procedural geometries, smooth 60fps delta-time loop.\n"
        "- Procedural Web Audio API sound effects (jump/shoot/boost/crash/score chimes) initialized on first click/keypress — no external audio files.\n"
        "- Clean arcade HUD (score, high score saved in localStorage, speed/health, controls hint), title overlay with Play button, and Game Over overlay with instant Restart (R key or button).\n"
        "- Smooth responsive keyboard/mouse controls and well-tuned physics/collision.\n"
        "- Keep the code clean and focused (~200-320 lines) so it generates fast and runs smoothly.\n"
        "- Output ONLY valid raw HTML starting with <!DOCTYPE html> and ending with </html>. No markdown fences or explanations."
    ),
    "2d_game": (
        "Build a complete, polished, addictive 2D HTML5 Canvas game inside ONE self-contained index.html file.\n"
        "Technical requirements:\n"
        "- Full-viewport responsive <canvas>, 60fps requestAnimationFrame delta-time loop, crisp visuals, particle bursts, and subtle screen shake.\n"
        "- Procedural Web Audio API sound effects (retro/synth SFX on actions and collisions) initialized on first interaction — zero external asset files.\n"
        "- Score, localStorage high score, difficulty progression, Pause (P), Start screen, and instant Restart (R or click).\n"
        "- Keep the code clean and focused (~180-280 lines) so it generates fast.\n"
        "- Output ONLY valid raw HTML starting with <!DOCTYPE html> and ending with </html>. No markdown fences or explanations."
    ),
    "website": (
        "Build a premium, production-quality, multi-section responsive website inside ONE self-contained index.html file.\n"
        "- Modern design system, Google Fonts, sticky navigation, bold hero, rich interactive sections, smooth animations/hover states, and detailed footer.\n"
        "- Working vanilla JavaScript interactivity (filters, search, cart, modals, or forms as appropriate) and realistic copy (zero lorem ipsum).\n"
        "- Output ONLY valid raw HTML starting with <!DOCTYPE html> and ending with </html>. No markdown fences or explanations."
    ),
    "web_app": (
        "Build a polished, fully functional interactive web application or utility tool inside ONE self-contained index.html file.\n"
        "- Clean modern UI (dark mode by default), responsive layout, real working state persisted in localStorage, keyboard shortcuts, and export/reset controls where useful.\n"
        "- Output ONLY valid raw HTML starting with <!DOCTYPE html> and ending with </html>. No markdown fences or explanations."
    ),
}


def _extract_html(raw: str) -> str:
    text = raw.strip()
    fence = re.search(r"```(?:html)?\s*(.*?)```", text, flags=re.IGNORECASE | re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    doc = re.search(r"(<!DOCTYPE html>.*</html>|<html\b.*</html>)", text, flags=re.IGNORECASE | re.DOTALL)
    return doc.group(1).strip() if doc else text


def _generate_html(prompt: str) -> str:
    attempts = [
        (MODEL, "low"),
        (FALLBACK_MODEL, None),
        (HEAVY_MODEL, "low"),
    ]
    candidates = [(m, lvl) for m, lvl in attempts if m not in _exhausted_models] or attempts

    last_err = None
    for idx, (model, level) in enumerate(candidates):
        try:
            start_t = time.time()
            print(f"  [Builder] Streaming from {model}...")
            hud.log(f"Streaming from {model}...")
            hud.set_subtitle(f"Contacting {model}...")

            cfg = (
                types.GenerateContentConfig(
                    thinking_config=types.ThinkingConfig(thinking_level=level)
                )
                if level
                else types.GenerateContentConfig()
            )

            parts: list[str] = []
            total_chars = 0
            total_lines = 1
            last_hud_ping = 0.0
            last_console_ping = 0.0
            got_first_token = False

            stream = builder_client.models.generate_content_stream(
                model=model,
                contents=prompt,
                config=cfg,
            )
            for chunk in stream:
                piece = getattr(chunk, "text", None) or ""
                if not piece:
                    continue

                if not got_first_token:
                    got_first_token = True
                    hud.log(f"Code stream started ({time.time() - start_t:.1f}s)")

                parts.append(piece)
                total_chars += len(piece)
                total_lines += piece.count("\n")

                now = time.time()
                elapsed = now - start_t
                if now - last_hud_ping >= 0.7:
                    last_hud_ping = now
                    hud.set_subtitle(
                        f"Writing code... {total_lines} lines ({total_chars / 1024:.1f} KB) — {elapsed:.0f}s"
                    )
                if now - last_console_ping >= 2.0:
                    last_console_ping = now
                    print(f"  [Builder] {total_lines} lines ({total_chars / 1024:.1f} KB) — {elapsed:.1f}s")

            raw = "".join(parts)
            html = _extract_html(raw)
            if "<html" in html.lower() or "<!doctype html" in html.lower():
                elapsed = time.time() - start_t
                print(f"  [Builder] Finished {total_lines} lines in {elapsed:.1f}s.")
                hud.log(f"Build ready ({total_lines} lines in {elapsed:.1f}s)")
                return html
            raise ValueError("Model returned incomplete HTML.")
        except Exception as err:
            last_err = err
            msg = str(err)
            if "PerDay" in msg or "free_tier_requests" in msg:
                _exhausted_models.add(model)
                print(f"  [Builder] {model} daily quota reached — skipping for this session.")
                hud.log(f"{model} quota hit — switching...")
            else:
                print(f"  [Builder] {model} failed: {msg[:140]}")
                hud.log(f"{model} failed — switching...")
            if idx < len(candidates) - 1:
                time.sleep(0.5)

    raise RuntimeError(f"All build models failed: {str(last_err)[:140]}")


def _save_and_open(html: str, label: str) -> Path:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", label.strip().lower()).strip("_")[:32] or "build"
    folder = OUTPUT_DIR / f"{datetime.datetime.now():%Y%m%d_%H%M%S}_{slug}"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "index.html"
    path.write_text(html, encoding="utf-8")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    LAST_BUILD_POINTER.write_text(str(path), encoding="utf-8")
    webbrowser.open(path.as_uri())
    return path


def build_project(project_type: str, description: str, name: str = "") -> str:
    """Build and launch a complete 2D game, 3D game, website, or interactive web app.

    ALWAYS prefer this tool over create_file whenever the user asks to build, make, or create
    a 2D game, 3D game, website, landing page, dashboard, or interactive web app.

    Args:
        project_type: One of: 3d_game, 2d_game, website, web_app
        description: Detailed description of what to build, theme, mechanics, or features
        name: Short project name for the folder, for example space_racer or portfolio
    """
    kind = project_type.lower().strip().replace(" ", "_").replace("-", "_")
    if kind not in PROMPTS:
        kind = "3d_game" if "3d" in kind else "2d_game" if "game" in kind else "website"

    hud.set_subtitle(f"Building {kind.replace('_', ' ')}...")
    hud.log(f"Builder started: {kind} ({name or 'custom'})")

    full_prompt = f"{PROMPTS[kind]}\n\nUser request:\n{description}"
    try:
        html = _generate_html(full_prompt)
        path = _save_and_open(html, name or kind)
    except Exception as err:
        hud.log(f"Build error: {str(err)[:50]}")
        hud.set_subtitle("Build failed, Sir.")
        return f"Sorry Sir, the build failed: {err}"

    print(f"  [Builder] Launched {path}")
    hud.log(f"Launched: {path.parent.name}")
    hud.set_subtitle(f"Launched {path.parent.name}")
    return f"Built and launched your {kind.replace('_', ' ')} in the browser, saved in {path.parent}."


def edit_last_build(changes: str) -> str:
    """Modify or upgrade the most recently built game, website, or web app and relaunch it.

    Use this when the user asks to tweak, fix, add features, change colors, adjust difficulty,
    or upgrade the game or website that Jarvis just built.

    Args:
        changes: Exact changes or new features the user wants applied to the last build
    """
    if not LAST_BUILD_POINTER.exists():
        return "I don't have a previous build saved yet, Sir. Ask me to build a game or website first."

    last_path = Path(LAST_BUILD_POINTER.read_text(encoding="utf-8").strip())
    if not last_path.exists():
        return "The last build file could not be found on disk."

    existing_html = last_path.read_text(encoding="utf-8")
    hud.set_subtitle("Upgrading last build...")
    hud.log(f"Editing: {last_path.parent.name}")

    edit_prompt = (
        "You are upgrading an existing self-contained index.html project.\n"
        "Apply the user's requested changes cleanly while keeping all existing working features intact.\n"
        "Output ONLY the complete updated HTML starting with <!DOCTYPE html> and ending with </html>. "
        "No markdown fences or explanations.\n\n"
        f"Requested changes:\n{changes}\n\n"
        f"Existing index.html:\n{existing_html}"
    )

    try:
        updated_html = _generate_html(edit_prompt)
        last_path.write_text(updated_html, encoding="utf-8")
        webbrowser.open(last_path.as_uri())
    except Exception as err:
        hud.log(f"Edit error: {str(err)[:50]}")
        hud.set_subtitle("Edit failed, Sir.")
        return f"Sorry Sir, I couldn't apply those edits: {err}"

    print(f"  [Builder] Updated {last_path}")
    hud.log("Updated build launched")
    hud.set_subtitle(f"Updated {last_path.parent.name}")
    return f"Updated and relaunched {last_path.parent.name}, Sir."


BUILDER = {
    "build_project": build_project,
    "edit_last_build": edit_last_build,
}