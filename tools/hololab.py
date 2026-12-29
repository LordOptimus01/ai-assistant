import json
import os
import queue
import re
import shutil
import socket
import subprocess
import threading
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from tools.logger import get_logger

log = get_logger("hololab")

BASE_DIR = Path(__file__).resolve().parent.parent
UI_PATH = BASE_DIR / "ui" / "hololab.html"
MODELS_DIR = BASE_DIR / "models"
MODELS_DIR.mkdir(parents=True, exist_ok=True)

SUPPORTED_EXTS = {".glb", ".gltf", ".obj", ".stl", ".png", ".jpg", ".jpeg", ".webp"}
BUILTIN_MODELS = [
    {"id": "arc_reactor", "label": "Mark VII Arc Reactor", "builtin": True},
    {"id": "orbital_core", "label": "Jarvis Quantum Core", "builtin": True},
    {"id": "cs_tree", "label": "3D Binary Search Tree", "builtin": True},
]

_MIME_MAP = {
    ".glb": "model/gltf-binary",
    ".gltf": "model/gltf+json",
    ".obj": "text/plain; charset=utf-8",
    ".stl": "application/octet-stream",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".html": "text/html; charset=utf-8",
}


def _hud_log(text: str) -> None:
    try:
        from tools import hud
        hud.log(text)
    except Exception:
        pass


def _release_python_webcam() -> None:
    """Stop tools/gestures.py if running so Windows doesn't block Chrome from using the webcam."""
    try:
        from tools.gestures import stop_gestures
        stop_gestures()
    except Exception:
        pass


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
                subprocess.Popen([exe, f"--app={url}", "--window-size=1400,840"])
                return
            except OSError:
                pass
    webbrowser.open(url)


def _list_models() -> list[dict[str, Any]]:
    items = list(BUILTIN_MODELS)
    if MODELS_DIR.is_dir():
        for p in sorted(MODELS_DIR.iterdir()):
            if p.is_file() and p.suffix.lower() in SUPPORTED_EXTS:
                items.append({
                    "id": p.name,
                    "label": p.stem.replace("_", " ").replace("-", " ").title() + f" ({p.suffix.lower()})",
                    "builtin": False,
                })
    return items


class _HoloLabServer:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._httpd: ThreadingHTTPServer | None = None
        self._port: int | None = None
        self._subscribers: set[queue.Queue[str]] = set()
        self.telemetry: dict[str, Any] = {
            "active_model": "arc_reactor",
            "shader": "gold",
            "backdrop": "grid",
            "explode_pct": 0,
            "scale_pct": 100,
            "locked": False,
            "selected_part": "",
            "part_count": 0,
            "hidden_count": 0,
        }

    def ensure_server(self, preferred_port: int = 8775) -> int:
        with self._lock:
            if self._httpd is not None and self._port is not None:
                return self._port

            srv = self

            class _Handler(BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def log_message(self, format: str, *args) -> None:
                    return

                def _send(self, data: bytes, ctype: str, status: int = 200) -> None:
                    self.send_response(status)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
                    self.end_headers()
                    self.wfile.write(data)

                def do_GET(self) -> None:
                    parsed = urllib.parse.urlsplit(self.path)
                    path = parsed.path

                    if path in ("/", "/hololab"):
                        if not UI_PATH.is_file():
                            self._send(b"ui/hololab.html missing", "text/plain", status=500)
                            return
                        self._send(UI_PATH.read_bytes(), "text/html; charset=utf-8")
                        return

                    if path == "/api/models":
                        self._send(json.dumps({"models": _list_models()}).encode("utf-8"), "application/json")
                        return

                    if path == "/api/state":
                        self._send(json.dumps(srv.get_telemetry()).encode("utf-8"), "application/json")
                        return

                    if path == "/api/stream":
                        self._handle_sse()
                        return

                    if path.startswith("/models/"):
                        fname = urllib.parse.unquote(path[len("/models/"):])
                        target = (MODELS_DIR / fname).resolve()
                        if not str(target).startswith(str(MODELS_DIR.resolve())) or not target.is_file():
                            self._send(b"Model not found", "text/plain", status=404)
                            return
                        ctype = _MIME_MAP.get(target.suffix.lower(), "application/octet-stream")
                        self._send(target.read_bytes(), ctype)
                        return

                    self._send(b"Not found", "text/plain", status=404)

                def do_POST(self) -> None:
                    parsed = urllib.parse.urlsplit(self.path)
                    length = int(self.headers.get("Content-Length", "0"))
                    body = self.rfile.read(length) if length > 0 else b""

                    if parsed.path == "/api/telemetry":
                        try:
                            data = json.loads(body.decode("utf-8"))
                            if isinstance(data, dict):
                                srv.update_telemetry(data)
                            self._send(b'{"ok":true}', "application/json")
                        except Exception:
                            self._send(b'{"ok":false}', "application/json", status=400)
                        return

                    if parsed.path == "/api/upload":
                        qs = urllib.parse.parse_qs(parsed.query)
                        raw_name = (qs.get("name") or ["model.glb"])[0]
                        safe_name = re.sub(r"[^a-zA-Z0-9._-]", "_", Path(raw_name).name)
                        ext = Path(safe_name).suffix.lower()
                        if ext not in SUPPORTED_EXTS:
                            self._send(b'{"error":"unsupported extension"}', "application/json", status=400)
                            return
                        dest = MODELS_DIR / safe_name
                        dest.write_bytes(body)
                        srv.emit({"type": "models_updated"})
                        _hud_log(f"HoloLab saved model: {safe_name}")
                        self._send(json.dumps({"ok": True, "name": safe_name}).encode("utf-8"), "application/json")
                        return

                    self._send(b'{"error":"not found"}', "application/json", status=404)

                def _handle_sse(self) -> None:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.close_connection = True

                    q = srv.subscribe()
                    try:
                        self.wfile.write(b": connected\n\n")
                        self.wfile.flush()
                        while True:
                            try:
                                frame = q.get(timeout=15.0)
                                self.wfile.write(frame.encode("utf-8"))
                                self.wfile.flush()
                            except queue.Empty:
                                self.wfile.write(b": ping\n\n")
                                self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                        pass
                    finally:
                        srv.unsubscribe(q)

            port = preferred_port
            try:
                httpd = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
            except OSError:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    s.bind(("127.0.0.1", 0))
                    port = s.getsockname()[1]
                httpd = ThreadingHTTPServer(("127.0.0.1", port), _Handler)

            httpd.daemon_threads = True
            threading.Thread(target=httpd.serve_forever, name="jarvis-hololab", daemon=True).start()
            self._httpd = httpd
            self._port = port
            log.info("HoloLab server live at http://127.0.0.1:%d/hololab", port)
            return port

    def subscribe(self) -> queue.Queue[str]:
        q: queue.Queue[str] = queue.Queue(maxsize=100)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[str]) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def has_clients(self) -> bool:
        with self._lock:
            return len(self._subscribers) > 0

    def emit(self, event: dict[str, Any]) -> None:
        frame = f"data: {json.dumps(event)}\n\n"
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(frame)
            except queue.Full:
                pass

    def update_telemetry(self, data: dict[str, Any]) -> None:
        with self._lock:
            self.telemetry.update(data)

    def get_telemetry(self) -> dict[str, Any]:
        with self._lock:
            return dict(self.telemetry)


_lab = _HoloLabServer()


def open_hololab() -> str:
    """Open the Bare-Hand 3D Hologram Lab window and pause Python webcam gestures cleanly."""
    _release_python_webcam()
    port = _lab.ensure_server()
    url = f"http://127.0.0.1:{port}/hololab"
    if not _lab.has_clients():
        _open_app_window(url)
    _hud_log("HoloLab launched")
    return f"Bare-Hand 3D Hologram Lab is live at {url}. Drop any .glb, .obj, or .stl into '{MODELS_DIR.name}/' or onto the window."


def hololab_control(action: str, target: str = "", value: int = 0) -> str:
    """Control the Bare-Hand 3D Hologram Lab workbench (models, exploded view, shaders, AR webcam, part inspection).

    Args:
        action: One of: open, close, load, explode, scale, depth, slice_min, slice_max, slice_feather, subject_focus, export_glb, shader, backdrop, lock, reset, inspect, hide_part, show_all, next_model, prev_model, list_models
        target: Model name ('arc_reactor', 'orbital_core', 'cs_tree', or filename), shader ('gold', 'doom', 'wireframe', 'solid'), backdrop ('grid' or 'ar'), or part name
        value: Numeric percentage for explode (0-100) or scale (35-260)
    """
    act = action.strip().lower()

    if act in ("open", "launch", "start"):
        msg = open_hololab()
        if target:
            _lab.emit({"type": "cmd", "action": "load", "target": target, "value": value})
        return msg

    if act == "list_models":
        names = [f"{m['label']} [{m['id']}]" for m in _list_models()]
        return "Available HoloLab models: " + ", ".join(names) + f". Add more .glb/.obj/.stl files to {MODELS_DIR}."

    if act == "inspect":
        t = _lab.get_telemetry()
        part = t.get("selected_part") or "none (point with your index finger or click a sub-part)"
        return (
            f"HoloLab active model: '{t.get('active_model')}', shader: {t.get('shader')}, "
            f"backdrop: {t.get('backdrop')}, explode: {t.get('explode_pct')}%, "
            f"currently pointed/selected part: {part}."
        )

    # Ensure window is open for interactive commands (except close)
    if act != "close" and not _lab.has_clients():
        open_hololab()

    if act in ("load", "model", "switch"):
        _lab.emit({"type": "cmd", "action": "load", "target": target or "arc_reactor", "value": 0})
        return f"Loaded '{target or 'arc_reactor'}' in HoloLab."

    if act == "explode":
        pct = max(0, min(100, int(value)))
        _lab.emit({"type": "cmd", "action": "explode", "target": "", "value": pct})
        return f"Set HoloLab exploded view to {pct}%."

    if act == "scale":
        pct = max(35, min(260, int(value or 100)))
        _lab.emit({"type": "cmd", "action": "scale", "target": "", "value": pct})
        return f"Scaled hologram to {pct}%."
    if act == "depth":
        pct = max(0, min(100, int(value or 55)))
        _lab.emit({"type": "cmd", "action": "depth", "target": "", "value": pct})
        return f"Set 2.5D image hologram depth intensity to {pct}%."
    if act == "slice_min":
        pct = max(0, min(100, int(value or 42)))
        _lab.emit({"type": "cmd", "action": "slice_min", "target": "", "value": pct})
        return f"Set HoloLab background slice cutoff to {pct}%."

    if act == "slice_max":
        pct = max(0, min(100, int(value or 88)))
        _lab.emit({"type": "cmd", "action": "slice_max", "target": "", "value": pct})
        return f"Set HoloLab near-foreground slice cap to {pct}%."

    if act == "slice_feather":
        pct = max(2, min(35, int(value or 12)))
        _lab.emit({"type": "cmd", "action": "slice_feather", "target": "", "value": pct})
        return f"Set HoloLab slice edge feather to {pct}%."

    if act == "subject_focus":
        mode = "off" if target.strip().lower() in ("off", "false", "0", "disable") else "on"
        _lab.emit({"type": "cmd", "action": "subject_focus", "target": mode, "value": 0})
        return f"Turned HoloLab subject center-focus {mode.upper()}."

    if act == "export_glb":
        _lab.emit({"type": "cmd", "action": "export_glb", "target": target, "value": 0})
        return "Exporting active hologram as a .glb into models/."

    if act == "shader":
        mode = target.strip().lower() or "gold"
        if mode in ("green", "emerald"):
            mode = "doom"
        elif mode in ("blueprint", "wire"):
            mode = "wireframe"
        elif mode in ("pbr", "realistic", "normal"):
            mode = "solid"
        _lab.emit({"type": "cmd", "action": "shader", "target": mode, "value": 0})
        return f"Switched HoloLab shader to {mode}."

    if act == "backdrop":
        bg = "ar" if target.strip().lower() in ("ar", "camera", "webcam", "live") else "grid"
        _lab.emit({"type": "cmd", "action": "backdrop", "target": bg, "value": 0})
        return f"Switched HoloLab backdrop to {'Live AR Webcam' if bg == 'ar' else 'Deep-Space Stark Grid'}."

    if act in ("lock", "unlock", "freeze"):
        arg = "off" if act == "unlock" else ("on" if act == "freeze" else target.strip().lower())
        _lab.emit({"type": "cmd", "action": "lock", "target": arg, "value": 0})
        return "Toggled HoloLab pose lock."

    if act in ("reset", "hide_part", "show_all", "next_model", "prev_model", "close"):
        _lab.emit({"type": "cmd", "action": act, "target": target, "value": value})
        return f"Executed HoloLab action '{act}'."

    return f"Unknown hololab_control action '{action}'."


HOLOLAB = {
    "hololab_control": hololab_control,
}


if __name__ == "__main__":
    print("=== J.A.R.V.I.S Bare-Hand 3D Hologram Lab ===")
    print(open_hololab())
    input("\nPress ENTER to shut down the HoloLab server...")