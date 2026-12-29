import json
import os
import queue
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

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

_MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".txt": "text/plain; charset=utf-8",
}


def _hud_log(text: str) -> None:
    try:
        from tools import hud
        hud.log(text)
    except Exception:
        pass


def _hud_subtitle(text: str) -> None:
    try:
        from tools import hud
        hud.set_subtitle(text)
    except Exception:
        pass


# =====================================================================
# LIVE STUDIO STATE, SSE EVENT BUS & BACKGROUND BUILD WORKER
# =====================================================================

class _LiveStudioManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._httpd: ThreadingHTTPServer | None = None
        self._port: int | None = None
        self._subscribers: set[queue.Queue[str]] = set()
        self._studio_opened = False

        self.status = "idle"  # idle | building | editing | done | error
        self.active_project = ""
        self.active_mode = ""
        self.engine = ""
        self.started_at = 0.0
        self.files: list[str] = []
        self.logs: list[dict[str, Any]] = []
        self.stream_buf = ""
        self.pending_tweaks: list[str] = []
        self._worker_busy = False

    def ensure_server(self, preferred_port: int = 8770) -> int:
        with self._lock:
            if self._httpd is not None and self._port is not None:
                return self._port

            mgr = self

            class _StudioHandler(BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def log_message(self, format: str, *args) -> None:
                    return

                def _send(self, data: bytes, content_type: str, status: int = 200) -> None:
                    self.send_response(status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
                    self.end_headers()
                    self.wfile.write(data)

                def do_GET(self) -> None:
                    parsed = urllib.parse.urlsplit(self.path)
                    path = parsed.path
                    qs = urllib.parse.parse_qs(parsed.query)

                    if path in ("/", "/studio"):
                        self._send(_STUDIO_HTML.encode("utf-8"), "text/html; charset=utf-8")
                        return

                    if path == "/api/state":
                        self._send(json.dumps(mgr.snapshot()).encode("utf-8"), "application/json")
                        return

                    if path == "/api/stream":
                        self._handle_sse()
                        return

                    if path == "/api/file":
                        proj = (qs.get("project") or [mgr.active_project])[0]
                        rel = (qs.get("path") or ["index.html"])[0]
                        self._serve_source_file(proj, rel)
                        return

                    self._serve_build_asset(path)

                def do_POST(self) -> None:
                    parsed = urllib.parse.urlsplit(self.path)
                    if parsed.path != "/api/tweak":
                        self._send(b'{"error":"not found"}', "application/json", status=404)
                        return
                    length = int(self.headers.get("Content-Length", "0"))
                    body = self.rfile.read(length) if length > 0 else b"{}"
                    try:
                        data = json.loads(body.decode("utf-8"))
                        instruction = str(data.get("instruction", "")).strip()
                        project = str(data.get("project", "")).strip()
                        if not instruction:
                            self._send(b'{"error":"empty instruction"}', "application/json", status=400)
                            return
                        msg = edit_last_build(instruction=instruction, project_name=project)
                        self._send(json.dumps({"ok": True, "message": msg}).encode("utf-8"), "application/json")
                    except Exception as err:
                        self._send(json.dumps({"ok": False, "error": str(err)}).encode("utf-8"), "application/json", status=400)

                def _handle_sse(self) -> None:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.close_connection = True

                    q = mgr.subscribe()
                    try:
                        init_payload = f"data: {json.dumps({'type': 'state', 'data': mgr.snapshot()})}\n\n"
                        self.wfile.write(init_payload.encode("utf-8"))
                        self.wfile.flush()
                        while True:
                            try:
                                chunk = q.get(timeout=15.0)
                                self.wfile.write(chunk.encode("utf-8"))
                                self.wfile.flush()
                            except queue.Empty:
                                self.wfile.write(b": ping\n\n")
                                self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                        pass
                    finally:
                        mgr.unsubscribe(q)

                def _serve_source_file(self, project: str, rel: str) -> None:
                    if not project:
                        self._send(b'{"error":"no active project"}', "application/json", status=404)
                        return
                    root = (BUILDS_DIR / project).resolve()
                    target = (root / rel).resolve()
                    if not str(target).startswith(str(root)) or not target.is_file():
                        self._send(b'{"error":"file not found"}', "application/json", status=404)
                        return
                    content = target.read_text(encoding="utf-8", errors="replace")
                    self._send(
                        json.dumps({"project": project, "path": rel, "content": content[:120000]}).encode("utf-8"),
                        "application/json",
                    )

                def _serve_build_asset(self, raw_path: str) -> None:
                    rel = urllib.parse.unquote(raw_path.lstrip("/"))
                    target = (BUILDS_DIR / rel).resolve()
                    builds_root = BUILDS_DIR.resolve()
                    if not str(target).startswith(str(builds_root)):
                        self._send(b"Forbidden", "text/plain", status=403)
                        return
                    if target.is_dir():
                        target = target / "index.html"
                    if not target.is_file():
                        self._send(b"Not found", "text/plain", status=404)
                        return
                    ctype = _MIME_TYPES.get(target.suffix.lower(), "application/octet-stream")
                    self._send(target.read_bytes(), ctype)

            port = preferred_port
            try:
                httpd = ThreadingHTTPServer(("127.0.0.1", port), _StudioHandler)
            except OSError:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    s.bind(("127.0.0.1", 0))
                    port = s.getsockname()[1]
                httpd = ThreadingHTTPServer(("127.0.0.1", port), _StudioHandler)

            httpd.daemon_threads = True
            threading.Thread(target=httpd.serve_forever, name="jarvis-builder-studio", daemon=True).start()
            self._httpd = httpd
            self._port = port
            log.info("Live Builder Studio server live at http://127.0.0.1:%d/studio", port)
            return port

    def subscribe(self) -> queue.Queue[str]:
        q: queue.Queue[str] = queue.Queue(maxsize=200)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[str]) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def emit(self, event: dict[str, Any]) -> None:
        frame = f"data: {json.dumps(event)}\n\n"
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(frame)
            except queue.Full:
                pass

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "status": self.status,
                "active_project": self.active_project,
                "active_mode": self.active_mode,
                "engine": self.engine,
                "elapsed": round(time.monotonic() - self.started_at, 1) if self.started_at and self._worker_busy else 0.0,
                "files": list(self.files),
                "logs": list(self.logs[-140:]),
                "stream_buf": self.stream_buf[-6000:],
                "pending_tweaks": list(self.pending_tweaks),
                "busy": self._worker_busy,
                "has_index": "index.html" in self.files,
            }

    def add_log(self, text: str, level: str = "info") -> None:
        entry = {"t": time.strftime("%H:%M:%S"), "level": level, "text": text}
        with self._lock:
            self.logs.append(entry)
            if len(self.logs) > 250:
                self.logs = self.logs[-200:]
        self.emit({"type": "log", "entry": entry})

    def push_delta(self, delta: str) -> None:
        if not delta:
            return
        with self._lock:
            self.stream_buf = (self.stream_buf + delta)[-12000:]
        self.emit({"type": "delta", "text": delta})

    def open_studio_window(self) -> str:
        port = self.ensure_server()
        url = f"http://127.0.0.1:{port}/studio"
        with self._lock:
            has_clients = len(self._subscribers) > 0
            already = self._studio_opened and has_clients
            self._studio_opened = True
        if not already:
            _open_app_window(url)
        return url

    def is_busy(self) -> bool:
        with self._lock:
            return self._worker_busy

    def queue_tweak(self, instruction: str) -> int:
        with self._lock:
            self.pending_tweaks.append(instruction)
            count = len(self.pending_tweaks)
        self.add_log(f"Queued live tweak #{count}: {instruction}", level="tweak")
        self.emit({"type": "state", "data": self.snapshot()})
        _hud_log(f"Builder tweak queued: {instruction[:38]}")
        return count

    def start_job(
        self,
        *,
        kind: str,
        project_dir: Path,
        mode: str,
        description: str,
        prompt: str,
    ) -> None:
        with self._lock:
            self._worker_busy = True
            self.status = "building" if kind == "build" else "editing"
            self.active_project = project_dir.name
            self.active_mode = mode
            self.started_at = time.monotonic()
            self.stream_buf = ""
            self.files = _list_project_files(project_dir)
            if kind == "build":
                self.logs = []
                self.pending_tweaks = []
        self.add_log(
            f"{'Starting new' if kind == 'build' else 'Editing'} {mode} project: {project_dir.name}",
            level="accent",
        )
        self.emit({"type": "state", "data": self.snapshot()})
        _hud_log(f"Builder live: {project_dir.name}")
        _hud_subtitle(f"BUILDER STUDIO // Working live on {project_dir.name}")

        threading.Thread(
            target=self._run_worker,
            args=(kind, project_dir, mode, description, prompt),
            name=f"jarvis-build-{project_dir.name}",
            daemon=True,
        ).start()

    def _run_worker(self, kind: str, project_dir: Path, mode: str, description: str, prompt: str) -> None:
        cur_kind = kind
        cur_prompt = prompt
        try:
            while True:
                stop_watch = threading.Event()
                watcher = threading.Thread(
                    target=self._watch_project_files,
                    args=(project_dir, stop_watch),
                    daemon=True,
                )
                watcher.start()
                try:
                    engine = _run_agy(cur_prompt, project_dir, effort="medium", studio=self)
                finally:
                    stop_watch.set()
                    watcher.join(timeout=1.5)

                if (project_dir / "index.html").exists():
                    _patch_three_importmap_on_disk(project_dir)

                files = _list_project_files(project_dir)
                _save_meta(project_dir, mode, description, engine, files)
                with self._lock:
                    self.engine = engine
                    self.files = files

                self.add_log(f"Pass finished ({engine}) — {len(files)} files ready.", level="ok")
                self.emit({"type": "reload", "project": project_dir.name, "files": files})

                # Drain any tweaks requested while Jarvis was busy!
                with self._lock:
                    if self.pending_tweaks:
                        batched = list(self.pending_tweaks)
                        self.pending_tweaks.clear()
                        self.status = "editing"
                        self.stream_buf = ""
                    else:
                        batched = []

                if not batched:
                    break

                combined = "\n".join(f"- {item}" for item in batched)
                self.add_log(f"Applying {len(batched)} queued live tweak(s)...", level="tweak")
                self.emit({"type": "state", "data": self.snapshot()})
                _hud_log(f"Builder applying {len(batched)} live tweak(s)")
                cur_kind = "edit"
                cur_prompt = (
                    f"Inspect the existing {mode} project files in this folder and apply ALL of the user's "
                    "live follow-up tweaks below directly on disk. Do NOT run shell commands or start servers.\n\n"
                    f"USER TWEAKS:\n{combined}"
                )

            with self._lock:
                self.status = "done"
                self._worker_busy = False
            self.emit({"type": "state", "data": self.snapshot()})
            _hud_log(f"Builder done: {project_dir.name}")
            _hud_subtitle(f"BUILDER STUDIO // {project_dir.name} ready!")
        except Exception as err:
            log.error("Builder worker failed: %s", err)
            with self._lock:
                self.status = "error"
                self._worker_busy = False
            self.add_log(f"Build error: {err}", level="error")
            self.emit({"type": "state", "data": self.snapshot()})
            _hud_log(f"Builder error: {str(err)[:45]}")
            _hud_subtitle(f"Builder error: {str(err)[:85]}")

    def _watch_project_files(self, project_dir: Path, stop_ev: threading.Event) -> None:
        last_mtimes: dict[str, float] = {}
        while not stop_ev.is_set():
            try:
                cur_mtimes: dict[str, float] = {}
                for p in project_dir.rglob("*"):
                    if p.is_file() and p.name != "project.json":
                        rel = p.relative_to(project_dir).as_posix()
                        cur_mtimes[rel] = p.stat().st_mtime
                if cur_mtimes != last_mtimes:
                    changed = [k for k, v in cur_mtimes.items() if last_mtimes.get(k) != v]
                    last_mtimes = cur_mtimes
                    files = sorted(cur_mtimes.keys())
                    with self._lock:
                        self.files = files
                    if changed:
                        self.add_log(f"Updated file(s): {', '.join(changed)}", level="file")
                        self.emit({
                            "type": "files_changed",
                            "project": project_dir.name,
                            "files": files,
                            "changed": changed,
                            "has_index": "index.html" in files,
                        })
            except Exception:
                pass
            stop_ev.wait(0.8)


_studio = _LiveStudioManager()


def _open_app_window(url: str) -> None:
    candidates = [
        shutil.which("chrome"),
        shutil.which("msedge"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ]
    for exe in candidates:
        if exe and Path(exe).is_file():
            try:
                subprocess.Popen([exe, f"--app={url}", "--window-size=1420,860"])
                return
            except OSError:
                pass
    webbrowser.open(url)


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
            "  1. PINNED HERO-TO-OBJECT TRANSFORMATION (`pin: true, scrub: 1, end: '+=240%'`): Give the hero generous top padding (`pt-24`) so the fixed nav NEVER clips the wordmark. As the user scrolls, the monumental wordmark scales/parts smoothly while a central CSS-3D layered hero object rotates in 3D, separates into exploded layers, and transitions smoothly through 3 timed caption beats.\n"
            "  2. PINNED STICKY STORY STAGE (`position: sticky` or `pin: true, scrub: 1, end: '+=320%'`): One persistent full-viewport visual stage stays locked in place while 4 narrative beats drive it smoothly through distinct live states forward AND backward.\n"
            "  3. HORIZONTAL SCRUBBED STORY TRACK (`pin: true, scrub: 1, end: '+=220%'`): Scrolling vertically glides a wide horizontal timeline/showcase track sideways (`xPercent`) with depth parallax and active-card scaling.\n"
            "- Add a sleek fixed right-side chapter rail (dots + live `00%–100%` scroll progress readout) and clickable chapter jumps via `lenis.scrollTo(...)`.\n"
            "- CRITICAL GSAP + LENIS RULES: Leave `pinSpacing: true`, NEVER use `anticipatePin` with Lenis, animate GPU properties (`transform`, `opacity`) only, keep `html, body { overflow-x: hidden; overflow-y: auto; }`, and call `document.fonts.ready.then(() => ScrollTrigger.refresh())`.\n"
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


def _run_agy(
    prompt: str,
    project_dir: Path,
    *,
    effort: str = "medium",
    timeout_sec: int = 300,
    studio: _LiveStudioManager | None = None,
) -> str:
    """Run Antigravity CLI headless inside `project_dir` with live stream-json forwarding."""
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
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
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
            if studio:
                studio.push_delta(line + "\n")
            continue

        evt_type = str(evt.get("event") or evt.get("type") or "")
        step = evt.get("step_update") if isinstance(evt.get("step_update"), dict) else {}
        result_obj = evt.get("result") if isinstance(evt.get("result"), dict) else {}

        if evt.get("model"):
            model_used = str(evt["model"])
        elif isinstance(evt.get("init"), dict) and evt["init"].get("model"):
            model_used = str(evt["init"]["model"])

        delta = (
            step.get("text_delta")
            or evt.get("text_delta")
            or evt.get("delta")
            or (evt.get("text") if evt_type in ("delta", "token", "text_delta") else "")
        )
        if isinstance(delta, str) and delta:
            if studio:
                studio.push_delta(delta)

        tool_name = (
            step.get("tool")
            or step.get("tool_name")
            or evt.get("tool")
            or evt.get("tool_name")
            or evt.get("name")
        )
        elapsed_s = time.monotonic() - t0

        if tool_name:
            msg = f"[+{elapsed_s:4.0f}s] tool -> {tool_name}"
            print(f"  [agy {msg}]", flush=True)
            if studio:
                studio.add_log(msg, level="tool")
        elif evt_type == "init":
            if studio:
                studio.add_log(f"Connected to Antigravity ({model_used})", level="accent")
        elif evt_type == "step_update" and not delta:
            step_label = step.get("status") or step.get("type") or step.get("step_type")
            if step_label and studio:
                studio.add_log(f"[+{elapsed_s:4.0f}s] step: {step_label}", level="info")
        elif evt_type and evt_type not in ("delta", "token", "text_delta", "thought_delta", "step_update"):
            msg = f"[+{elapsed_s:4.0f}s] {evt_type}"
            print(f"  [agy {msg}]", flush=True)
            if studio:
                studio.add_log(msg, level="info")

        err_msg = evt.get("error") or result_obj.get("error")
        if err_msg:
            last_error = str(err_msg)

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
    """Launch a live background build in Live Builder Studio so you can watch and steer it in real time."""
    if _studio.is_busy():
        count = _studio.queue_tweak(description)
        return (
            f"I'm currently building '{_studio.active_project}'. I queued your request (#{count}) "
            "and will apply it automatically right after this pass finishes."
        )

    mode = _detect_mode(description, project_type)
    slug = _slugify(project_name or description)
    project_dir = BUILDS_DIR / f"{slug}-{time.strftime('%H%M%S')}"
    project_dir.mkdir(parents=True, exist_ok=True)

    _save_meta(project_dir, mode, description, "starting...", [])
    studio_url = _studio.open_studio_window()
    prompt = _agy_prompt_for(description, mode)

    _studio.start_job(
        kind="build",
        project_dir=project_dir,
        mode=mode,
        description=description,
        prompt=prompt,
    )
    return (
        f"Started building '{project_dir.name}' ({mode}) live in Builder Studio at {studio_url}. "
        "Watch me code in the left pane and tell me any tweaks anytime — even while I'm still building."
    )


def edit_last_build(instruction: str, project_name: str = "") -> str:
    """Apply a specific change to the active/last project live, or queue it if a build is in progress."""
    if _studio.is_busy():
        count = _studio.queue_tweak(instruction)
        return (
            f"Got it — queued tweak #{count} for '{_studio.active_project}'. "
            "I'll apply it automatically the second this pass finishes and hot-reload your preview."
        )

    project_dir, meta = _load_target_project(project_name)
    mode = meta.get("mode", "webapp")
    studio_url = _studio.open_studio_window()

    edit_prompt = (
        f"Inspect the existing {mode} project files in this folder and update them per the request below.\n"
        "Edit the files directly on disk. Do NOT run shell commands or start servers.\n\n"
        f"REQUEST:\n{instruction}"
    )

    _studio.start_job(
        kind="edit",
        project_dir=project_dir,
        mode=mode,
        description=meta.get("description", ""),
        prompt=edit_prompt,
    )
    return (
        f"Applying your edit to '{project_dir.name}' live in Builder Studio ({studio_url}). "
        "The preview will hot-reload automatically as soon as the files update."
    )


BUILDER = {
    "build_project": build_project,
    "edit_last_build": edit_last_build,
}


# =====================================================================
# LIVE BUILDER STUDIO UI (Split-Screen Stream + Code + Hot Preview)
# =====================================================================

_STUDIO_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>J.A.R.V.I.S // Live Builder Studio</title>
<style>
  :root {
    --bg: #07080c;
    --panel: #0f1118;
    --panel-2: #151822;
    --accent: #eab308;
    --accent-dim: rgba(234, 179, 8, 0.24);
    --border: rgba(255, 255, 255, 0.08);
    --text: #f3f4f6;
    --muted: #9ca3af;
    --ok: #4ade80;
    --info: #38bdf8;
    --err: #f87171;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body {
    height: 100%; overflow: hidden;
    background: var(--bg); color: var(--text);
    font-family: "Segoe UI", system-ui, -apple-system, sans-serif;
  }
  .shell { display: flex; flex-direction: column; height: 100vh; }
  header {
    display: flex; align-items: center; justify-content: space-between;
    padding: 10px 16px; background: #0b0d13; border-bottom: 1px solid var(--border);
    gap: 12px;
  }
  .brand { display: flex; align-items: center; gap: 10px; font-weight: 700; font-size: 13px; letter-spacing: 0.08em; color: var(--accent); }
  .dot { width: 10px; height: 10px; border-radius: 50%; background: var(--accent); box-shadow: 0 0 12px var(--accent); }
  .dot.busy { background: #38bdf8; box-shadow: 0 0 14px #38bdf8; animation: pulse 1s infinite; }
  .dot.done { background: var(--ok); box-shadow: 0 0 12px var(--ok); }
  .dot.error { background: var(--err); box-shadow: 0 0 12px var(--err); }
  @keyframes pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.35; } }
  .meta-bar { display: flex; align-items: center; gap: 8px; font-size: 12px; }
  .pill { padding: 4px 10px; border-radius: 999px; background: var(--panel-2); border: 1px solid var(--border); color: var(--muted); }
  .pill.accent { color: var(--accent); border-color: var(--accent-dim); font-weight: 600; }
  .actions { display: flex; gap: 8px; }
  button {
    cursor: pointer; border: 1px solid var(--border); border-radius: 8px;
    background: var(--panel-2); color: var(--text); padding: 6px 11px;
    font-size: 12px; font-weight: 600; transition: all 0.15s;
  }
  button:hover { border-color: var(--accent); color: var(--accent); }
  .btn-accent { background: var(--accent); color: #09090b; border-color: var(--accent); }
  .btn-accent:hover { color: #09090b; filter: brightness(1.08); }

  .workspace { display: grid; grid-template-columns: 430px 1fr; flex: 1; min-height: 0; }
  @media (max-width: 960px) { .workspace { grid-template-columns: 1fr; grid-template-rows: 48% 52%; } }

  .left {
    display: flex; flex-direction: column; min-height: 0;
    background: var(--panel); border-right: 1px solid var(--border);
  }
  .tabs { display: flex; gap: 6px; padding: 10px 12px 8px; border-bottom: 1px solid var(--border); }
  .tab { flex: 1; padding: 6px; font-size: 11.5px; text-transform: uppercase; letter-spacing: 0.06em; }
  .tab.active { background: var(--accent-dim); color: var(--accent); border-color: var(--accent); }

  .files-bar {
    display: flex; gap: 6px; flex-wrap: wrap; padding: 8px 12px;
    border-bottom: 1px solid var(--border); background: rgba(0, 0, 0, 0.22);
    min-height: 38px; align-items: center;
  }
  .file-chip {
    font-family: "Consolas", monospace; font-size: 11px; padding: 3px 9px;
    border-radius: 999px; background: var(--panel-2); border: 1px solid var(--border);
    color: var(--muted); cursor: pointer;
  }
  .file-chip.active, .file-chip:hover { border-color: var(--accent); color: var(--accent); }

  .pane-body { flex: 1; min-height: 0; overflow-y: auto; padding: 10px 12px; font-family: "Consolas", "JetBrains Mono", monospace; font-size: 12px; line-height: 1.5; }
  .log-line { margin-bottom: 5px; word-break: break-word; }
  .log-t { color: #6b7280; margin-right: 6px; }
  .lvl-accent { color: var(--accent); font-weight: 600; }
  .lvl-tool { color: var(--info); }
  .lvl-file { color: #c084fc; }
  .lvl-tweak { color: #fb923c; font-weight: 600; }
  .lvl-ok { color: var(--ok); font-weight: 600; }
  .lvl-error { color: var(--err); font-weight: 600; }

  .stream-box {
    margin-top: 10px; padding: 9px; border-radius: 8px;
    background: #080a0f; border: 1px solid var(--border);
    color: #d1d5db; white-space: pre-wrap; font-size: 11.5px; display: none;
  }
  .stream-box.show { display: block; }

  .code-view { display: none; white-space: pre; overflow: auto; color: #e5e7eb; font-size: 11.5px; tab-size: 2; }
  .code-view.show { display: block; }

  .queue-banner {
    display: none; padding: 7px 12px; background: rgba(251, 146, 60, 0.14);
    border-top: 1px solid rgba(251, 146, 60, 0.35); color: #fdba74; font-size: 11.5px;
  }
  .queue-banner.show { display: block; }

  .tweak-form {
    display: flex; gap: 8px; padding: 10px 12px;
    border-top: 1px solid var(--border); background: #0b0d13;
  }
  .tweak-input {
    flex: 1; background: var(--panel-2); color: var(--text);
    border: 1px solid var(--border); border-radius: 8px;
    padding: 8px 10px; font-size: 12.5px; outline: none;
  }
  .tweak-input:focus { border-color: var(--accent); }

  .right { position: relative; display: flex; flex-direction: column; min-height: 0; background: #040507; }
  .preview-frame-wrap { flex: 1; display: flex; justify-content: center; align-items: stretch; min-height: 0; background: #040507; }
  iframe { width: 100%; height: 100%; border: none; background: #fff; transition: width 0.25s ease; }
  iframe.mobile { width: 410px; border-left: 1px solid var(--border); border-right: 1px solid var(--border); }
  .placeholder {
    position: absolute; inset: 0; display: flex; flex-direction: column;
    align-items: center; justify-content: center; gap: 10px;
    background: radial-gradient(circle at center, #141109 0%, #050608 65%);
    color: var(--muted); font-size: 13px; text-align: center; padding: 24px;
  }
  .placeholder b { color: var(--accent); font-size: 15px; letter-spacing: 0.08em; }
  .placeholder.hidden { display: none; }
</style>
</head>
<body>
<div class="shell">
  <header>
    <div class="brand">
      <div id="status-dot" class="dot"></div>
      <span>J.A.R.V.I.S // LIVE BUILDER STUDIO</span>
    </div>
    <div class="meta-bar">
      <span id="proj-pill" class="pill accent">No active project</span>
      <span id="status-pill" class="pill">IDLE</span>
    </div>
    <div class="actions">
      <button id="viewport-btn" title="Toggle Desktop / Mobile width">Mobile View</button>
      <button id="reload-btn">Reload Preview</button>
      <button id="open-tab-btn">Open Fullscreen</button>
    </div>
  </header>

  <div class="workspace">
    <section class="left">
      <div class="tabs">
        <button id="tab-live" class="tab active">Live Activity</button>
        <button id="tab-code" class="tab">Inspect Code</button>
      </div>
      <div id="files-bar" class="files-bar">
        <span style="font-size:11px; color:var(--muted);">Waiting for files...</span>
      </div>
      <div id="pane-body" class="pane-body">
        <div id="log-list"></div>
        <div id="stream-box" class="stream-box"></div>
        <pre id="code-view" class="code-view"></pre>
      </div>
      <div id="queue-banner" class="queue-banner"></div>
      <form id="tweak-form" class="tweak-form">
        <input id="tweak-input" class="tweak-input" type="text" placeholder="Steer live: e.g. 'make buttons neon green'..." />
        <button class="btn-accent" type="submit">Steer</button>
      </form>
    </section>

    <section class="right">
      <div class="preview-frame-wrap">
        <iframe id="preview" title="Live Build Preview"></iframe>
      </div>
      <div id="placeholder" class="placeholder">
        <b>ASSEMBLING WORKSPACE</b>
        <span id="placeholder-msg">Live preview will appear automatically the moment index.html is written.</span>
      </div>
    </section>
  </div>
</div>

<script>
const statusDot = document.getElementById("status-dot");
const projPill = document.getElementById("proj-pill");
const statusPill = document.getElementById("status-pill");
const filesBar = document.getElementById("files-bar");
const paneBody = document.getElementById("pane-body");
const logList = document.getElementById("log-list");
const streamBox = document.getElementById("stream-box");
const codeView = document.getElementById("code-view");
const queueBanner = document.getElementById("queue-banner");
const preview = document.getElementById("preview");
const placeholder = document.getElementById("placeholder");
const placeholderMsg = document.getElementById("placeholder-msg");
const tabLive = document.getElementById("tab-live");
const tabCode = document.getElementById("tab-code");
const tweakForm = document.getElementById("tweak-form");
const tweakInput = document.getElementById("tweak-input");
const viewportBtn = document.getElementById("viewport-btn");

let curProject = "";
let curFile = "";
let activeTab = "live";
let reloadTimer = null;

function setTab(tab) {
  activeTab = tab;
  tabLive.classList.toggle("active", tab === "live");
  tabCode.classList.toggle("active", tab === "code");
  logList.style.display = tab === "live" ? "block" : "none";
  streamBox.classList.toggle("show", tab === "live" && streamBox.textContent.trim().length > 0);
  codeView.classList.toggle("show", tab === "code");
}
tabLive.addEventListener("click", () => setTab("live"));
tabCode.addEventListener("click", () => {
  setTab("code");
  if (curProject && curFile) loadCode(curProject, curFile);
});

function appendLog(entry) {
  const row = document.createElement("div");
  row.className = `log-line lvl-${entry.level || "info"}`;
  row.innerHTML = `<span class="log-t">[${entry.t}]</span>${String(entry.text).replace(/</g, "&lt;")}`;
  logList.appendChild(row);
  while (logList.children.length > 200) logList.removeChild(logList.firstChild);
  if (activeTab === "live") paneBody.scrollTop = paneBody.scrollHeight;
}

function renderFiles(files) {
  filesBar.innerHTML = "";
  if (!files || files.length === 0) {
    filesBar.innerHTML = `<span style="font-size:11px; color:var(--muted);">Waiting for files...</span>`;
    return;
  }
  if (!curFile || !files.includes(curFile)) {
    curFile = files.includes("index.html") ? "index.html" : files[0];
  }
  for (const f of files) {
    const chip = document.createElement("span");
    chip.className = `file-chip ${f === curFile ? "active" : ""}`;
    chip.textContent = f;
    chip.addEventListener("click", () => {
      curFile = f;
      renderFiles(files);
      setTab("code");
      loadCode(curProject, f);
    });
    filesBar.appendChild(chip);
  }
}

async function loadCode(project, path) {
  if (!project || !path) return;
  try {
    const res = await fetch(`/api/file?project=${encodeURIComponent(project)}&path=${encodeURIComponent(path)}`);
    if (!res.ok) return;
    const data = await res.json();
    codeView.textContent = data.content || "";
  } catch (_) {}
}

function schedulePreviewReload(project) {
  if (!project) return;
  clearTimeout(reloadTimer);
  reloadTimer = setTimeout(() => {
    placeholder.classList.add("hidden");
    preview.src = `/${encodeURIComponent(project)}/index.html?v=${Date.now()}`;
  }, 450);
}

function applyState(s) {
  curProject = s.active_project || "";
  projPill.textContent = curProject ? `${curProject} (${s.active_mode || "app"})` : "No active project";
  statusPill.textContent = (s.status || "idle").toUpperCase();
  statusDot.className = "dot " + (s.busy ? "busy" : (s.status === "done" ? "done" : (s.status === "error" ? "error" : "")));

  logList.innerHTML = "";
  for (const entry of (s.logs || [])) appendLog(entry);

  streamBox.textContent = s.stream_buf || "";
  streamBox.classList.toggle("show", activeTab === "live" && streamBox.textContent.trim().length > 0);

  renderFiles(s.files || []);
  if (s.pending_tweaks && s.pending_tweaks.length > 0) {
    queueBanner.textContent = `Queued live tweaks (${s.pending_tweaks.length}): ${s.pending_tweaks.join(" | ")}`;
    queueBanner.classList.add("show");
  } else {
    queueBanner.classList.remove("show");
  }

  if (curProject && s.has_index) {
    if (!preview.src || !preview.src.includes(encodeURIComponent(curProject))) {
      schedulePreviewReload(curProject);
    }
  } else if (s.busy) {
    placeholder.classList.remove("hidden");
    placeholderMsg.textContent = `Coding ${curProject}... preview will hot-reload the moment index.html lands.`;
  }
}

document.getElementById("reload-btn").addEventListener("click", () => {
  if (curProject) schedulePreviewReload(curProject);
});
document.getElementById("open-tab-btn").addEventListener("click", () => {
  if (curProject) window.open(`/${encodeURIComponent(curProject)}/index.html?v=${Date.now()}`, "_blank");
});
viewportBtn.addEventListener("click", () => {
  const isMob = preview.classList.toggle("mobile");
  viewportBtn.textContent = isMob ? "Desktop View" : "Mobile View";
});

tweakForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = tweakInput.value.trim();
  if (!text) return;
  tweakInput.value = "";
  try {
    const res = await fetch("/api/tweak", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ instruction: text, project: curProject }),
    });
    const data = await res.json();
    if (!res.ok) appendLog({ t: new Date().toTimeString().slice(0, 8), level: "error", text: data.error || "Tweak failed" });
  } catch (err) {
    appendLog({ t: new Date().toTimeString().slice(0, 8), level: "error", text: String(err) });
  }
});

function connectStream() {
  const es = new EventSource("/api/stream");
  es.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === "state") {
      applyState(msg.data);
    } else if (msg.type === "log") {
      appendLog(msg.entry);
    } else if (msg.type === "delta") {
      streamBox.textContent = (streamBox.textContent + msg.text).slice(-6000);
      if (activeTab === "live") {
        streamBox.classList.add("show");
        paneBody.scrollTop = paneBody.scrollHeight;
      }
    } else if (msg.type === "files_changed") {
      curProject = msg.project;
      renderFiles(msg.files || []);
      if (activeTab === "code" && curFile && (msg.changed || []).includes(curFile)) {
        loadCode(curProject, curFile);
      }
      if (msg.has_index) schedulePreviewReload(curProject);
    } else if (msg.type === "reload") {
      curProject = msg.project;
      renderFiles(msg.files || []);
      if (activeTab === "code" && curFile) loadCode(curProject, curFile);
      schedulePreviewReload(curProject);
    }
  };
  es.onerror = () => {
    es.close();
    setTimeout(connectStream, 1500);
  };
}
connectStream();
</script>
</body>
</html>
"""


if __name__ == "__main__":
    print("=== J.A.R.V.I.S Live Builder Studio Test ===")
    result = build_project(
        description=(
            "A sleek neon cyber-arcade 2D dodge game called 'NEON PULSE' with glowing trail particles, "
            "power-up shields, combo multiplier, synthesized Web Audio SFX, and localStorage high score."
        ),
        project_type="game",
        project_name="neon-pulse",
    )
    print("\n" + result)
    input("\nPress ENTER when done watching/previewing to stop the Studio server...")