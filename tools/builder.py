import json
import re
import shutil
import socket
import subprocess
import threading
import time
import webbrowser
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import config
from tools.logger import get_logger

log = get_logger("builder")

BASE_DIR = Path(__file__).resolve().parent.parent
BUILDS_DIR = Path(getattr(config, "BUILDS_DIR", BASE_DIR / "builds"))
BUILDS_DIR.mkdir(parents=True, exist_ok=True)
LAST_BUILD_META = BUILDS_DIR / ".jarvis_last_build.json"

_IMPORTMAP_RE = re.compile(
    r"<script\s+type=[\"']importmap[\"'][^>]*>(.*?)</script>",
    flags=re.DOTALL | re.IGNORECASE,
)

_server_lock = threading.Lock()
_server_instance: ThreadingHTTPServer | None = None
_server_port: int | None = None


class _NoCacheHandler(SimpleHTTPRequestHandler):
    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        super().end_headers()

    def log_message(self, format: str, *args) -> None:
        return


def _ensure_preview_server(preferred_port: int = 8765) -> int:
    global _server_instance, _server_port
    with _server_lock:
        if _server_instance is not None and _server_port is not None:
            return _server_port

        handler = partial(_NoCacheHandler, directory=str(BUILDS_DIR))
        port = preferred_port
        try:
            httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
        except OSError:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
            httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)

        httpd.daemon_threads = True
        threading.Thread(target=httpd.serve_forever, name="jarvis-preview-server", daemon=True).start()
        _server_instance = httpd
        _server_port = port
        log.info("Builder preview server live at http://127.0.0.1:%d", port)
        return port


def _find_agy() -> str | None:
    """Locate the Antigravity CLI binary on PATH or default Windows install location."""
    found = shutil.which("agy")
    if found:
        return found
    for candidate in (
        Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe",
        Path.home() / ".local" / "bin" / "agy.exe",
        Path.home() / ".local" / "bin" / "agy.cmd",
        Path.home() / ".local" / "bin" / "agy",
    ):
        if candidate.is_file():
            return str(candidate)
    return None


def _slugify(text: str, max_len: int = 36) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:max_len].strip("-") or "jarvis-project"


def _detect_mode(description: str, project_type: str) -> str:
    mode = (project_type or "auto").strip().lower()
    if mode in ("scrollytelling", "scroll", "landing", "portfolio", "showcase"):
        return "scrollytelling"
    if mode in ("game", "2d", "3d", "arcade"):
        return "game"
    if mode in ("webapp", "app", "website", "tool", "dashboard"):
        return "webapp"

    text = description.lower()
    if any(k in text for k in ("scrollytelling", "scroll", "parallax", "landing", "showcase", "portfolio", "apple-style", "dribbble")):
        return "scrollytelling"
    if any(k in text for k in ("game", "shooter", "platformer", "racing", "arcade", "spaceship", "playable", "3d world")):
        return "game"
    return "webapp"


def _patch_three_importmap_on_disk(project_dir: Path) -> None:
    """Ensure Three.js addon imports resolve if the generated project uses Three.js."""
    index_file = project_dir / "index.html"
    if not index_file.exists():
        return
    html = index_file.read_text(encoding="utf-8", errors="ignore")
    js_text = "\n".join(
        p.read_text(encoding="utf-8", errors="ignore")
        for p in project_dir.rglob("*.js")
    )
    combined = html + "\n" + js_text
    if "three" not in combined.lower():
        return

    three_entries = {
        "three": "https://cdn.jsdelivr.net/npm/three@0.188.0/build/three.module.js",
        "three/addons/": "https://cdn.jsdelivr.net/npm/three@0.188.0/examples/jsm/",
        "three/examples/jsm/": "https://cdn.jsdelivr.net/npm/three@0.188.0/examples/jsm/",
    }
    match = _IMPORTMAP_RE.search(html)
    if match:
        try:
            data = json.loads(match.group(1))
            data.setdefault("imports", {}).update(three_entries)
            replacement = f'<script type="importmap">\n{json.dumps(data, indent=2)}\n</script>'
        except json.JSONDecodeError:
            replacement = f'<script type="importmap">\n{json.dumps({"imports": three_entries}, indent=2)}\n</script>'
        html = html[:match.start()] + replacement + html[match.end():]
    elif 'from "three' in combined or "from 'three" in combined:
        replacement = f'<script type="importmap">\n{json.dumps({"imports": three_entries}, indent=2)}\n</script>'
        html = html.replace("</head>", f"  {replacement}\n</head>", 1)

    index_file.write_text(html, encoding="utf-8")


def _list_project_files(project_dir: Path) -> list[str]:
    return sorted(
        p.relative_to(project_dir).as_posix()
        for p in project_dir.rglob("*")
        if p.is_file() and p.name != "project.json"
    )


def _save_meta(project_dir: Path, mode: str, description: str, engine: str, files: list[str]) -> None:
    meta = {
        "project_name": project_dir.name,
        "project_dir": str(project_dir),
        "mode": mode,
        "description": description,
        "engine": engine,
        "files": files,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    (project_dir / "project.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    LAST_BUILD_META.write_text(json.dumps(meta, indent=2), encoding="utf-8")


def _load_target_project(project_name: str = "") -> tuple[Path, dict]:
    if project_name:
        candidate = BUILDS_DIR / project_name
        if not candidate.exists():
            candidate = BUILDS_DIR / _slugify(project_name)
        if candidate.is_dir():
            meta_file = candidate / "project.json"
            meta = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else {}
            return candidate, meta

    if LAST_BUILD_META.exists():
        meta = json.loads(LAST_BUILD_META.read_text(encoding="utf-8"))
        candidate = Path(meta.get("project_dir", ""))
        if candidate.is_dir():
            return candidate, meta

    raise FileNotFoundError("No previous build found. Use build_project first.")


def _agy_prompt_for(description: str, mode: str) -> str:
    if mode == "scrollytelling":
        craft = (
            "Build a TRUE Awwwards-level SCROLLYTELLING experience (NOT a normal stacked SaaS landing page!) "
            "directly in the current folder by creating `index.html`, `styles.css`, and `app.js`.\n"
            "STACK (CDN only — do NOT run npm, install packages, or run shell commands):\n"
            "- Google Fonts (Plus Jakarta Sans or Host Grotesk + JetBrains Mono)\n"
            "- Tailwind CSS CDN (`https://cdn.tailwindcss.com`)\n"
            "- Lucide Icons (`https://unpkg.com/lucide@latest`, call `lucide.createIcons()`)\n"
            "- Lenis (`lenis@1`) synced with GSAP 3.15.1 + ScrollTrigger (`cdnjs.cloudflare.com/ajax/libs/gsap/3.15.1/`)\n"
            "TRUE SCROLLYTELLING ARCHITECTURE (NON-NEGOTIABLE — SCROLL MUST ACT AS A PLAYHEAD):\n"
            "- Do NOT build 5 static vertically stacked sections with simple fade-ins.\n"
            "- Build at least THREE genuine scroll-linked (`scrub: 1`) choreographed sequences using GSAP ScrollTrigger:\n"
            "  1. PINNED HERO-TO-OBJECT TRANSFORMATION (`pin: true, scrub: 1, end: '+=240%'`): Give the hero generous top padding (`pt-24`) so the fixed nav NEVER clips the wordmark. As the user scrolls, the monumental wordmark scales/parts smoothly while a central CSS-3D layered hero object (e.g., metallic card or product hardware with 3D `preserve-3d` exploded layers + glowing chip/core + floating callout tags) rotates in 3D, separates into exploded layers, and transitions smoothly through 3 timed caption beats.\n"
            "  2. PINNED STICKY STORY STAGE (`position: sticky` or `pin: true, scrub: 1, end: '+=320%'`): One persistent full-viewport visual stage stays locked in place while 4 narrative beats drive it smoothly through distinct live states (e.g., Card Swipe -> Policy Ceiling Hit -> Live Slack Ping -> One-Hold Approved) — updating charts, phone screen, badges, and progress indicators continuously with scroll progress (forward AND backward).\n"
            "  3. HORIZONTAL SCRUBBED STORY TRACK (`pin: true, scrub: 1, end: '+=220%'`): Scrolling vertically glides a wide horizontal timeline/showcase track sideways (`xPercent`) with depth parallax and active-card scaling.\n"
            "- Add a sleek fixed right-side chapter rail (dots + live `00%–100%` scroll progress readout) and clickable chapter jumps via `lenis.scrollTo(...)`.\n"
            "- CRITICAL GSAP + LENIS RULES: Leave `pinSpacing: true`, NEVER use `anticipatePin` with Lenis (causes jumps), animate GPU properties (`transform`, `opacity`) only, keep `html, body { overflow-x: hidden; overflow-y: auto; }`, and call `document.fonts.ready.then(() => ScrollTrigger.refresh())`.\n"
            "- Keep the exact same studio visual polish: crisp 1px borders, high-contrast surfaces, realistic interactive product UI mockups, and working buttons/hold interactions.\n"
        )
    elif mode == "game":
        craft = (
            "Build a polished, immediately playable browser game directly in the current folder by "
            "creating `index.html`, `styles.css`, and `app.js` (CDN only — no npm or shell commands).\n"
            "- Use Three.js 0.188.0 via importmap if 3D, or DPR-scaled full-viewport HTML5 Canvas if 2D.\n"
            "- Include delta-time physics (dt <= 0.05), synthesized Web Audio SFX with Mute toggle, "
            "localStorage high score, sleek glass HUD, Pause (`P`), Restart (`R`), particles, and screen shake.\n"
        )
    else:
        craft = (
            "Build a Linear/Stripe-caliber interactive web application directly in the current folder by "
            "creating `index.html`, `styles.css`, and `app.js` (CDN only — no npm or shell commands).\n"
            "- Load Tailwind CSS CDN, Google Fonts, and Lucide Icons.\n"
            "- Every button, filter, modal, form, and keyboard shortcut must be 100% functional with "
            "`localStorage` persistence, realistic starter data, and toast notifications (zero `alert()`).\n"
        )

    return (
        f"{craft}\n"
        f"PROJECT BRIEF:\n{description}\n\n"
        "Write `index.html`, `styles.css`, and `app.js` directly in the current folder right away. "
        "Do NOT run shell commands, do NOT start a server, and keep tool calls minimal."
    )


def _run_agy(prompt: str, project_dir: Path, *, effort: str = "medium", timeout_sec: int = 300) -> str:
    """Run Antigravity CLI headless inside `project_dir` with live stream-json progress."""
    agy_bin = _find_agy()
    if not agy_bin:
        raise FileNotFoundError("Antigravity CLI (`agy`) not found. Install it first.")

    cmd = [
        agy_bin,
        "-p", prompt,
        "--mode", "accept-edits",
        "--effort", effort,
        "--output-format", "stream-json",
        "--print-timeout", f"{timeout_sec}s",
    ]
    agy_model = getattr(config, "AGY_MODEL", "").strip()
    if agy_model:
        cmd.extend(["--model", agy_model])

    t0 = time.monotonic()
    proc = subprocess.Popen(
        cmd,
        cwd=str(project_dir),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )

    last_error = ""
    model_used = agy_model or f"default ({effort})"
    assert proc.stdout is not None
    for raw_line in proc.stdout:
        line = raw_line.strip()
        if not line:
            continue
        try:
            evt = json.loads(line)
        except json.JSONDecodeError:
            continue

        evt_type = str(evt.get("type") or evt.get("event") or "")
        tool_name = evt.get("tool") or evt.get("tool_name") or evt.get("name")
        if evt.get("model"):
            model_used = str(evt["model"])
        if tool_name:
            print(f"  [agy +{time.monotonic() - t0:4.0f}s] tool -> {tool_name}", flush=True)
        elif evt_type and evt_type not in ("delta", "token", "text_delta", "thought_delta"):
            print(f"  [agy +{time.monotonic() - t0:4.0f}s] {evt_type}", flush=True)
        if evt.get("error"):
            last_error = str(evt["error"])

    stderr_text = (proc.stderr.read() if proc.stderr else "").strip()
    returncode = proc.wait(timeout=30)
    elapsed = time.monotonic() - t0

    if returncode != 0:
        detail = last_error or stderr_text or f"exit code {returncode}"
        raise RuntimeError(f"agy exited with {returncode} after {elapsed:.1f}s: {detail[:300]}")

    label = f"antigravity-cli ({model_used}, {elapsed:.1f}s)"
    log.info("Antigravity build OK | %s | dir=%s", label, project_dir.name)
    return label


def build_project(
    description: str,
    project_type: str = "auto",
    project_name: str = "",
) -> str:
    """Build a studio-grade website, scrollytelling showcase, web app, or browser game using Antigravity CLI."""
    mode = _detect_mode(description, project_type)
    slug = _slugify(project_name or description)
    project_dir = BUILDS_DIR / f"{slug}-{time.strftime('%H%M%S')}"
    project_dir.mkdir(parents=True, exist_ok=True)

    print(f"Building '{project_dir.name}' ({mode}) via Antigravity CLI (effort=medium)...", flush=True)
    prompt = _agy_prompt_for(description, mode)
    engine = _run_agy(prompt, project_dir, effort="medium")

    if not (project_dir / "index.html").exists():
        raise RuntimeError(f"Antigravity finished without creating index.html in {project_dir}.")

    _patch_three_importmap_on_disk(project_dir)
    files = _list_project_files(project_dir)
    _save_meta(project_dir, mode, description, engine, files)

    port = _ensure_preview_server()
    url = f"http://127.0.0.1:{port}/{project_dir.name}/index.html"
    webbrowser.open(url)

    return (
        f"Built your {mode} project '{project_dir.name}' ({len(files)} files: {', '.join(files)}) "
        f"using {engine}. Opened live preview at {url}"
    )


def edit_last_build(instruction: str, project_name: str = "") -> str:
    """Edit the most recently built project directly on disk using Antigravity CLI."""
    project_dir, meta = _load_target_project(project_name)
    mode = meta.get("mode", "webapp")

    edit_prompt = (
        f"Inspect the existing {mode} project files in this folder and update them per the request below.\n"
        "Edit the files directly on disk. Do NOT run shell commands or start servers.\n\n"
        f"REQUEST:\n{instruction}"
    )

    print(f"Editing '{project_dir.name}' via Antigravity CLI (effort=medium)...", flush=True)
    engine = _run_agy(edit_prompt, project_dir, effort="medium")

    _patch_three_importmap_on_disk(project_dir)
    files = _list_project_files(project_dir)
    _save_meta(project_dir, mode, meta.get("description", ""), engine, files)

    port = _ensure_preview_server()
    url = f"http://127.0.0.1:{port}/{project_dir.name}/index.html?v={int(time.time())}"
    webbrowser.open(url)
    return f"Updated '{project_dir.name}' ({', '.join(files)}) using {engine}. Preview: {url}"


BUILDER = {
    "build_project": build_project,
    "edit_last_build": edit_last_build,
}


if __name__ == "__main__":
    print("=== J.A.R.V.I.S Split-Brain Builder Test (Antigravity CLI) ===")
    result = build_project(
        description=(
            "A Delbueno-caliber editorial scrollytelling landing page for 'VERVE' — corporate spend "
            "management cards where rules live inside the card and approvals take one hold. "
            "Palette: crisp white (#FDFDFD) + deep forest (#010C06) alternating chapters, jade (#6A9842) "
            "and citron (#B4D8AA) accents, coral (#E85D4A) strictly for over-limit numbers. "
            "1) Hero: massive lowercase 'verve' wordmark, interactive press-and-hold approval pill with SVG "
            "progress ring that approves Lucía's €232 Berlin hotel Slack request live. "
            "2) Approvals: sticky split section with high-contrast mobile queue synced to a live Slack DM feed. "
            "3) Policies: scrubbed animated bar chart inside a citron-tinted architectural card showing spend bars "
            "hitting the €180 ceiling with a coral €52 overage segment. "
            "4) Insights: interactive 12-month Berlin timeline with a working 1-click button to raise the rule "
            "to €240 for all 140 employees and watch the bars/KPIs update live. "
            "5) CTA: sleek metallic tilt-interactive VERVE corporate card with chip/EMV details + waitlist form."
        ),
        project_type="scrollytelling",
        project_name="verve-agy",
    )
    print("\n" + result)
    input("\nPress ENTER when done previewing to stop the local server...")