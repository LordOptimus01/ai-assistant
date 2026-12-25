import base64
import ctypes
from ctypes import wintypes
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import shutil
import socket
import struct
import subprocess
import threading
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Callable

from tools.logger import get_logger

log = get_logger("gestures")

BASE_DIR = Path(__file__).resolve().parent.parent
MODELS_DIR = BASE_DIR / "models"
MODELS_DIR.mkdir(parents=True, exist_ok=True)
MODEL_PATH = MODELS_DIR / "gesture_recognizer.task"
SETTINGS_PATH = BASE_DIR / "gesture_settings.json"

MODEL_URLS = (
    "https://storage.googleapis.com/mediapipe-models/gesture_recognizer/gesture_recognizer/float16/latest/gesture_recognizer.task",
    "https://huggingface.co/litert-community/MediaPipe-GestureRecognizer/resolve/main/gesture_recognizer.task",
)

GESTURE_LABELS = {
    "Open_Palm": "Open Palm (✋)",
    "Closed_Fist": "Closed Fist (✊)",
    "Thumb_Up": "Thumbs Up (👍)",
    "Thumb_Down": "Thumbs Down (👎)",
    "Victory": "Peace / Victory (✌️)",
    "Pointing_Up": "Pointing Up (☝️)",
    "ILoveYou": "Rock / I-Love-You (🤟)",
    "Swipe_Left": "Hand Swipe Left (⬅️)",
    "Swipe_Right": "Hand Swipe Right (➡️)",
}

AVAILABLE_ACTIONS = {
    "none": "Disabled (Do Nothing)",
    "play_pause": "Media Play / Pause",
    "mute": "Mute / Unmute Volume",
    "volume_up": "Volume Up",
    "volume_down": "Volume Down",
    "next_track": "Next Media Track",
    "prev_track": "Previous Media Track",
    "next_tab": "Browser Next Tab (Ctrl+Tab)",
    "prev_tab": "Browser Prev Tab (Ctrl+Shift+Tab)",
    "next_slide": "Next Slide (Right Arrow)",
    "prev_slide": "Previous Slide (Left Arrow)",
    "scroll_up": "Scroll Page Up",
    "scroll_down": "Scroll Page Down",
    "alt_tab": "Switch Window (Alt+Tab)",
    "screenshot": "Screenshot (Win+Shift+S)",
    "toggle_air_mouse": "Toggle Accessibility Air Mouse",
}

PROFILE_PRESETS: dict[str, dict[str, Any]] = {
    "media": {
        "pinch_mode": "scroll",
        "swipes_enabled": True,
        "mappings": {
            "Open_Palm": "play_pause",
            "Closed_Fist": "mute",
            "Thumb_Up": "volume_up",
            "Thumb_Down": "volume_down",
            "Victory": "next_tab",
            "Pointing_Up": "prev_tab",
            "ILoveYou": "toggle_air_mouse",
            "Swipe_Left": "prev_track",
            "Swipe_Right": "next_track",
        },
    },
    "air_mouse": {
        "pinch_mode": "off",
        "swipes_enabled": False,
        "mappings": {
            "Open_Palm": "none",
            "Closed_Fist": "none",
            "Thumb_Up": "scroll_up",
            "Thumb_Down": "scroll_down",
            "Victory": "none",
            "Pointing_Up": "none",
            "ILoveYou": "toggle_air_mouse",
            "Swipe_Left": "none",
            "Swipe_Right": "none",
        },
    },
    "slides": {
        "pinch_mode": "scroll",
        "swipes_enabled": True,
        "mappings": {
            "Open_Palm": "play_pause",
            "Closed_Fist": "mute",
            "Thumb_Up": "next_slide",
            "Thumb_Down": "prev_slide",
            "Victory": "screenshot",
            "Pointing_Up": "none",
            "ILoveYou": "toggle_air_mouse",
            "Swipe_Left": "prev_slide",
            "Swipe_Right": "next_slide",
        },
    },
}

DEFAULT_SETTINGS: dict[str, Any] = {
    "profile": "media",
    "mirror_camera": True,
    "doom_gestures_enabled": True,
    "hold_seconds": 0.45,
    "cooldown_seconds": 1.0,
    "pinch_threshold": 0.058,
    "pinch_mode": "scroll",
    "swipes_enabled": True,
    "air_mouse_smoothing": 0.30,
    "air_mouse_margin": 0.14,
    "mappings": dict(PROFILE_PRESETS["media"]["mappings"]),
}


def load_settings() -> dict[str, Any]:
    data = json.loads(json.dumps(DEFAULT_SETTINGS))
    if SETTINGS_PATH.exists():
        try:
            saved = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                mappings = saved.pop("mappings", None)
                data.update(saved)
                if isinstance(mappings, dict):
                    data["mappings"].update(mappings)
        except Exception as err:
            log.warning("Could not parse gesture_settings.json, using defaults: %s", err)
    return data


def save_settings(settings: dict[str, Any]) -> None:
    SETTINGS_PATH.write_text(json.dumps(settings, indent=2), encoding="utf-8")


# =====================================================================
# NATIVE WINDOWS INPUT ENGINE (DPI-Proof SendInput)
# =====================================================================

_user32 = ctypes.windll.user32
try:
    _user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    try:
        _user32.SetProcessDPIAware()
    except Exception:
        pass

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_ABSOLUTE = 0x8000

VK_TAB = 0x09
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_LEFT = 0x25
VK_RIGHT = 0x27
VK_LWIN = 0x5B
VK_S = 0x53
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


def _send_inputs(*inputs: _INPUT) -> None:
    arr = (_INPUT * len(inputs))(*inputs)
    _user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))


def _key_input(vk: int, key_up: bool = False) -> _INPUT:
    return _INPUT(
        type=INPUT_KEYBOARD,
        union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP if key_up else 0, time=0, dwExtraInfo=0)),
    )


def _tap_key(vk: int) -> None:
    _send_inputs(_key_input(vk, False), _key_input(vk, True))


def _tap_combo(*vks: int) -> None:
    downs = [_key_input(vk, False) for vk in vks]
    ups = [_key_input(vk, True) for vk in reversed(vks)]
    _send_inputs(*(downs + ups))


def _mouse_event(flags: int, data: int = 0) -> None:
    _send_inputs(
        _INPUT(
            type=INPUT_MOUSE,
            union=_INPUT_UNION(mi=_MOUSEINPUT(dx=0, dy=0, mouseData=ctypes.c_uint32(data).value, dwFlags=flags, time=0, dwExtraInfo=0)),
        )
    )


def _move_cursor_norm(nx: float, ny: float) -> None:
    dx = int(min(max(nx, 0.0), 1.0) * 65535)
    dy = int(min(max(ny, 0.0), 1.0) * 65535)
    _send_inputs(
        _INPUT(
            type=INPUT_MOUSE,
            union=_INPUT_UNION(
                mi=_MOUSEINPUT(dx=dx, dy=dy, mouseData=0, dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, time=0, dwExtraInfo=0)
            ),
        )
    )


def _ensure_model() -> Path:
    if MODEL_PATH.exists() and MODEL_PATH.stat().st_size > 1_000_000:
        return MODEL_PATH
    log.info("Downloading MediaPipe gesture_recognizer.task (~8.4 MB)...")
    print("Downloading MediaPipe gesture_recognizer.task (~8.4 MB, one-time)...", flush=True)
    tmp = MODEL_PATH.with_suffix(".tmp")
    last_err = None
    for url in MODEL_URLS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=60) as resp, tmp.open("wb") as out:
                while chunk := resp.read(65536):
                    out.write(chunk)
            tmp.replace(MODEL_PATH)
            return MODEL_PATH
        except Exception as err:
            last_err = err
            if tmp.exists():
                tmp.unlink(missing_ok=True)
    raise RuntimeError(f"Failed to download gesture_recognizer.task: {last_err}")


# =====================================================================
# PURE-STDLIB WEBSOCKET + HTTP BRIDGE + DOOM ORB EVENT BUS
# =====================================================================

_WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _ws_read_exact(conn: socket.socket, n: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def _ws_send_frame(conn: socket.socket, payload: bytes, opcode: int = 0x1) -> None:
    header = bytearray([0x80 | opcode])
    length = len(payload)
    if length < 126:
        header.append(length)
    elif length < 65536:
        header.append(126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", length))
    conn.sendall(bytes(header) + payload)


class _GestureBridgeServer:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._httpd: ThreadingHTTPServer | None = None
        self._port: int | None = None
        self._clients: set[socket.socket] = set()
        self._left_down = False
        self._settings = load_settings()
        self._persona_mode = "jarvis"  # "jarvis" | "shattered" | "doom"
        self._orb_listeners: list[Callable[[str, dict[str, Any]], None]] = []

    @property
    def active_clients(self) -> int:
        with self._lock:
            return len(self._clients)

    @property
    def persona_mode(self) -> str:
        with self._lock:
            return self._persona_mode

    def register_orb_listener(self, cb: Callable[[str, dict[str, Any]], None]) -> None:
        with self._lock:
            if cb not in self._orb_listeners:
                self._orb_listeners.append(cb)

    def _emit_orb_event(self, event_name: str, payload: dict[str, Any]) -> None:
        with self._lock:
            listeners = list(self._orb_listeners)
        for cb in listeners:
            try:
                cb(event_name, payload)
            except Exception as err:
                log.warning("Orb listener error on %s: %s", event_name, err)

    def set_persona_mode(self, mode: str) -> str:
        m = mode.strip().lower()
        if m not in ("jarvis", "shattered", "doom"):
            raise ValueError("Mode must be 'jarvis', 'shattered', or 'doom'.")
        with self._lock:
            self._persona_mode = m
        self.broadcast({"type": "persona", "mode": m})
        ev = "doom_activate" if m == "doom" else ("orb_blast" if m == "shattered" else "jarvis_restore")
        self._emit_orb_event(ev, {"mode": m})
        log.info("Persona mode set -> %s", m.upper())
        return m

    def url(self, query: str = "") -> str:
        port = self.ensure_started()
        return f"http://localhost:{port}/{query}"

    def ensure_started(self, preferred_port: int = 8766) -> int:
        with self._lock:
            if self._httpd is not None and self._port is not None:
                return self._port

            _ensure_model()
            bridge = self

            class _Handler(BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def log_message(self, format: str, *args) -> None:
                    return

                def _send_bytes(self, data: bytes, content_type: str, status: int = 200) -> None:
                    self.send_response(status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(data)

                def do_GET(self) -> None:
                    path = self.path.split("?", 1)[0]
                    if path == "/ws":
                        self._handle_websocket()
                        return
                    if path in ("/", "/index.html"):
                        self._send_bytes(_HUD_HTML.encode("utf-8"), "text/html; charset=utf-8")
                        return
                    if path == "/model/gesture_recognizer.task":
                        self._send_bytes(MODEL_PATH.read_bytes(), "application/octet-stream")
                        return
                    if path == "/api/config":
                        payload = json.dumps({
                            "settings": bridge.get_settings(),
                            "persona": bridge.persona_mode,
                            "gestures": GESTURE_LABELS,
                            "actions": AVAILABLE_ACTIONS,
                            "presets": PROFILE_PRESETS,
                        }).encode("utf-8")
                        self._send_bytes(payload, "application/json")
                        return
                    self._send_bytes(b"Not found", "text/plain", status=404)

                def do_POST(self) -> None:
                    path = self.path.split("?", 1)[0]
                    length = int(self.headers.get("Content-Length", "0"))
                    body = self.rfile.read(length) if length > 0 else b"{}"
                    if path == "/api/settings":
                        try:
                            new_cfg = json.loads(body.decode("utf-8"))
                            updated = bridge.update_settings(new_cfg)
                            self._send_bytes(json.dumps(updated).encode("utf-8"), "application/json")
                        except Exception as err:
                            self._send_bytes(json.dumps({"error": str(err)}).encode("utf-8"), "application/json", status=400)
                        return
                    self._send_bytes(b"Not found", "text/plain", status=404)

                def _handle_websocket(self) -> None:
                    key = self.headers.get("Sec-WebSocket-Key")
                    if not key:
                        self._send_bytes(b"Missing Sec-WebSocket-Key", "text/plain", status=400)
                        return
                    accept = base64.b64encode(hashlib.sha1((key.strip() + _WS_MAGIC).encode("ascii")).digest()).decode("ascii")
                    response = (
                        "HTTP/1.1 101 Switching Protocols\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                    )
                    self.connection.sendall(response.encode("ascii"))
                    try:
                        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except OSError:
                        pass

                    bridge.register_client(self.connection)
                    try:
                        bridge.send_to_client(self.connection, {"type": "settings", "data": bridge.get_settings()})
                        bridge.send_to_client(self.connection, {"type": "persona", "mode": bridge.persona_mode})
                        while True:
                            hdr = _ws_read_exact(self.connection, 2)
                            if not hdr:
                                break
                            opcode = hdr[0] & 0x0F
                            masked = bool(hdr[1] & 0x80)
                            plen = hdr[1] & 0x7F
                            if plen == 126:
                                ext = _ws_read_exact(self.connection, 2)
                                if not ext:
                                    break
                                plen = struct.unpack("!H", ext)[0]
                            elif plen == 127:
                                ext = _ws_read_exact(self.connection, 8)
                                if not ext:
                                    break
                                plen = struct.unpack("!Q", ext)[0]

                            mask_key = _ws_read_exact(self.connection, 4) if masked else None
                            if masked and mask_key is None:
                                break
                            payload = _ws_read_exact(self.connection, plen) if plen > 0 else b""
                            if payload is None:
                                break
                            if mask_key:
                                payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))

                            if opcode == 0x8:
                                break
                            if opcode == 0x9:
                                _ws_send_frame(self.connection, payload, opcode=0xA)
                                continue
                            if opcode == 0x1 and payload:
                                try:
                                    bridge.handle_event(json.loads(payload.decode("utf-8")))
                                except Exception as err:
                                    log.warning("Bad gesture WS event: %s", err)
                    except (ConnectionResetError, ConnectionAbortedError, OSError):
                        pass
                    finally:
                        bridge.unregister_client(self.connection)
                        self.close_connection = True

            port = preferred_port
            try:
                httpd = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
            except OSError:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    s.bind(("127.0.0.1", 0))
                    port = s.getsockname()[1]
                httpd = ThreadingHTTPServer(("127.0.0.1", port), _Handler)

            httpd.daemon_threads = True
            threading.Thread(target=httpd.serve_forever, name="jarvis-gesture-server", daemon=True).start()
            self._httpd = httpd
            self._port = port
            log.info("Zero-DLL Gesture + Doom Engine live at http://localhost:%d", port)
            return port

    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._settings))

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            merged = load_settings()
            mappings = patch.get("mappings")
            for k, v in patch.items():
                if k != "mappings":
                    merged[k] = v
            if isinstance(mappings, dict):
                merged["mappings"].update(mappings)
            save_settings(merged)
            self._settings = merged
        self.broadcast({"type": "settings", "data": merged})
        return merged

    def register_client(self, conn: socket.socket) -> None:
        with self._lock:
            self._clients.add(conn)

    def unregister_client(self, conn: socket.socket) -> None:
        with self._lock:
            self._clients.discard(conn)
            if self._left_down and not self._clients:
                _mouse_event(MOUSEEVENTF_LEFTUP)
                self._left_down = False

    def send_to_client(self, conn: socket.socket, obj: dict[str, Any]) -> None:
        try:
            _ws_send_frame(conn, json.dumps(obj).encode("utf-8"), opcode=0x1)
        except OSError:
            pass

    def broadcast(self, obj: dict[str, Any]) -> None:
        raw = json.dumps(obj).encode("utf-8")
        with self._lock:
            clients = list(self._clients)
        for conn in clients:
            try:
                _ws_send_frame(conn, raw, opcode=0x1)
            except OSError:
                pass

    def stop_clients(self) -> None:
        self.broadcast({"type": "shutdown"})
        with self._lock:
            if self._left_down:
                _mouse_event(MOUSEEVENTF_LEFTUP)
                self._left_down = False

    def handle_event(self, msg: dict[str, Any]) -> None:
        etype = msg.get("type", "")
        if etype == "move":
            _move_cursor_norm(float(msg.get("x", 0.5)), float(msg.get("y", 0.5)))
        elif etype == "left_down":
            if not self._left_down:
                _mouse_event(MOUSEEVENTF_LEFTDOWN)
                self._left_down = True
        elif etype == "left_up":
            if self._left_down:
                _mouse_event(MOUSEEVENTF_LEFTUP)
                self._left_down = False
        elif etype == "left_click":
            _mouse_event(MOUSEEVENTF_LEFTDOWN)
            _mouse_event(MOUSEEVENTF_LEFTUP)
        elif etype == "right_click":
            _mouse_event(MOUSEEVENTF_RIGHTDOWN)
            _mouse_event(MOUSEEVENTF_RIGHTUP)
        elif etype == "wheel":
            _mouse_event(MOUSEEVENTF_WHEEL, int(msg.get("delta", 0)))
        elif etype == "action":
            self._execute_action(str(msg.get("action", "")))
        elif etype == "orb_event":
            ev = str(msg.get("event", ""))
            if ev == "orb_blast":
                with self._lock:
                    self._persona_mode = "shattered"
                log.info("SNAP DETECTED -> Orb shattered into shards!")
                print("  [DOOM] SNAP! Orb shattered — show open palm and close into fist to forge DOOM!", flush=True)
            elif ev == "doom_activate":
                with self._lock:
                    self._persona_mode = "doom"
                log.info("FIST LOCKED -> DOOM MODE ACTIVATED (Emerald Core + Deep Voice)!")
                print("  [DOOM] BATTLEWORLD CONVERGED -> DOOM MODE LOCKED (Emerald Green).", flush=True)
            elif ev == "jarvis_restore":
                with self._lock:
                    self._persona_mode = "jarvis"
                log.info("Restored J.A.R.V.I.S gold mode.")
                print("  [J.A.R.V.I.S] Restored Gold Core.", flush=True)
            self._emit_orb_event(ev, msg)

    def _execute_action(self, action: str) -> None:
        if not action or action == "none":
            return
        if action == "play_pause":
            _tap_key(VK_MEDIA_PLAY_PAUSE)
        elif action == "mute":
            _tap_key(VK_VOLUME_MUTE)
        elif action == "volume_up":
            _tap_key(VK_VOLUME_UP)
            _tap_key(VK_VOLUME_UP)
        elif action == "volume_down":
            _tap_key(VK_VOLUME_DOWN)
            _tap_key(VK_VOLUME_DOWN)
        elif action == "next_track":
            _tap_key(VK_MEDIA_NEXT_TRACK)
        elif action == "prev_track":
            _tap_key(VK_MEDIA_PREV_TRACK)
        elif action == "next_tab":
            _tap_combo(VK_CONTROL, VK_TAB)
        elif action == "prev_tab":
            _tap_combo(VK_CONTROL, VK_SHIFT, VK_TAB)
        elif action == "next_slide":
            _tap_key(VK_RIGHT)
        elif action == "prev_slide":
            _tap_key(VK_LEFT)
        elif action == "scroll_up":
            _mouse_event(MOUSEEVENTF_WHEEL, 360)
        elif action == "scroll_down":
            _mouse_event(MOUSEEVENTF_WHEEL, -360)
        elif action == "alt_tab":
            _tap_combo(VK_MENU, VK_TAB)
        elif action == "screenshot":
            _tap_combo(VK_LWIN, VK_SHIFT, VK_S)
        elif action == "toggle_air_mouse":
            cur = self.get_settings().get("profile", "media")
            new_prof = "media" if cur == "air_mouse" else "air_mouse"
            preset = PROFILE_PRESETS[new_prof]
            self.update_settings({
                "profile": new_prof,
                "pinch_mode": preset["pinch_mode"],
                "swipes_enabled": preset["swipes_enabled"],
                "mappings": dict(preset["mappings"]),
            })
            self.broadcast({"type": "toast", "text": f"MODE -> {new_prof.upper().replace('_', ' ')}"})
            return

        label = AVAILABLE_ACTIONS.get(action, action)
        self.broadcast({"type": "toast", "text": label})


_bridge = _GestureBridgeServer()


def _open_hud_window(url: str) -> None:
    candidates = [
        shutil.which("msedge"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("chrome"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ]
    for exe in candidates:
        if exe and Path(exe).is_file():
            try:
                subprocess.Popen([exe, f"--app={url}", "--window-size=1020,740"])
                return
            except OSError:
                pass
    webbrowser.open(url)


# =====================================================================
# PUBLIC JARVIS TOOLS & ORB/VOICE HOOKS
# =====================================================================

def get_persona_mode() -> str:
    """Return current persona state: 'jarvis', 'shattered', or 'doom'."""
    return _bridge.persona_mode


def register_orb_listener(callback: Callable[[str, dict[str, Any]], None]) -> None:
    """Register a callback(event_name, payload) for your desktop HUD orb and voice engine."""
    _bridge.register_orb_listener(callback)


def set_persona_mode(mode: str = "jarvis") -> str:
    """Switch between 'jarvis' (gold orb, normal voice) and 'doom' (emerald orb, deep Doom voice)."""
    m = _bridge.set_persona_mode(mode)
    if m == "doom":
        return "Doom mode engaged. Emerald core online. Voice deepened until you restore Jarvis."
    if m == "shattered":
        return "Orb shattered. Show an open palm and close your fist to forge Doom."
    return "Restored J.A.R.V.I.S mode. Gold core and normal voice back online."


def start_gestures(profile: str = "", show_preview: bool = True) -> str:
    """Start the WebGL/WASM Gesture, Accessibility & Doom Orb HUD."""
    p = profile.strip().lower()
    if p in PROFILE_PRESETS:
        preset = PROFILE_PRESETS[p]
        _bridge.update_settings({
            "profile": p,
            "pinch_mode": preset["pinch_mode"],
            "swipes_enabled": preset["swipes_enabled"],
            "mappings": dict(preset["mappings"]),
        })
    url = _bridge.url()
    if _bridge.active_clients == 0:
        _open_hud_window(url)
    return (
        f"Gesture & Doom HUD live at {url} (profile='{_bridge.get_settings()['profile']}'). "
        "Snap your fingers to shatter the orb, then close an open palm into a fist to unleash Doom!"
    )


def stop_gestures() -> str:
    """Stop webcam gesture tracking and release the camera immediately."""
    _bridge.stop_clients()
    return "Stopped webcam gesture tracking and released the camera."


def open_gesture_settings() -> str:
    """Open the Gesture & Accessibility HUD and settings panel."""
    url = _bridge.url("?panel=settings")
    if _bridge.active_clients == 0:
        _open_hud_window(url)
    return f"Opened Gesture & Accessibility Settings at {url}."


def configure_gestures(
    profile: str = "",
    gesture: str = "",
    action: str = "",
    hold_seconds: float = -1.0,
) -> str:
    """Update gesture settings by voice (switch profile, remap a gesture, or tune hold duration)."""
    patch: dict[str, Any] = {}
    changes: list[str] = []

    if profile:
        p = profile.strip().lower()
        if p not in PROFILE_PRESETS:
            return f"Unknown profile '{p}'. Choose from: {', '.join(PROFILE_PRESETS)}."
        preset = PROFILE_PRESETS[p]
        patch["profile"] = p
        patch["pinch_mode"] = preset["pinch_mode"]
        patch["swipes_enabled"] = preset["swipes_enabled"]
        patch["mappings"] = dict(preset["mappings"])
        changes.append(f"profile={p}")

    if gesture and action:
        if gesture not in GESTURE_LABELS:
            return f"Unknown gesture '{gesture}'. Valid: {', '.join(GESTURE_LABELS)}."
        if action not in AVAILABLE_ACTIONS:
            return f"Unknown action '{action}'. Valid: {', '.join(AVAILABLE_ACTIONS)}."
        patch.setdefault("mappings", {})[gesture] = action
        changes.append(f"{gesture}->{action}")

    if hold_seconds > 0:
        val = round(max(0.15, min(1.5, float(hold_seconds))), 2)
        patch["hold_seconds"] = val
        changes.append(f"hold={val}s")

    if not changes:
        return f"Gesture profile='{_bridge.get_settings()['profile']}', persona='{_bridge.persona_mode}'"

    _bridge.update_settings(patch)
    return f"Updated gesture settings ({', '.join(changes)}) and synced live."


GESTURES = {
    "start_gestures": start_gestures,
    "stop_gestures": stop_gestures,
    "open_gesture_settings": open_gesture_settings,
    "configure_gestures": configure_gestures,
    "set_persona_mode": set_persona_mode,
}


# =====================================================================
# UNIFIED DARK-GOLD / DOOM-EMERALD GESTURE & ORB HUD
# =====================================================================

_HUD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>J.A.R.V.I.S // Gesture, Accessibility & DOOM Core</title>
<style>
  :root {
    --bg: #08090d;
    --panel: #11131b;
    --panel-2: #171a24;
    --accent: #eab308;
    --accent-dim: rgba(234, 179, 8, 0.22);
    --border-soft: rgba(255, 255, 255, 0.08);
    --text: #f3f4f6;
    --muted: #9ca3af;
    --ok: #4ade80;
    --danger: #f87171;
  }
  body.doom-theme {
    --accent: #22c55e;
    --accent-dim: rgba(34, 197, 94, 0.30);
    background: radial-gradient(circle at top left, #071d12 0%, #050807 58%);
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    background: radial-gradient(circle at top left, #151410 0%, var(--bg) 52%);
    color: var(--text);
    font-family: "Segoe UI", system-ui, -apple-system, sans-serif;
    min-height: 100vh;
    display: flex;
    flex-direction: column;
    transition: background 0.5s ease;
  }
  header {
    display: flex; align-items: center; justify-content: space-between;
    padding: 11px 18px; border-bottom: 1px solid var(--border-soft);
    background: rgba(10, 12, 16, 0.92);
  }
  .brand { display: flex; align-items: center; gap: 10px; font-weight: 700; letter-spacing: 0.08em; color: var(--accent); font-size: 13px; }
  .orb-dot { width: 12px; height: 12px; border-radius: 50%; background: var(--accent); box-shadow: 0 0 14px var(--accent); transition: background 0.25s, box-shadow 0.25s; }
  .orb-dot.active { background: var(--ok); box-shadow: 0 0 16px var(--ok); }
  .orb-dot.paused { background: var(--danger); box-shadow: 0 0 12px var(--danger); }
  .pills { display: flex; gap: 8px; align-items: center; font-size: 12px; }
  .pill { padding: 4px 10px; border-radius: 999px; background: var(--panel-2); border: 1px solid var(--border-soft); color: var(--muted); font-variant-numeric: tabular-nums; }
  .pill.accent { color: var(--accent); border-color: var(--accent-dim); font-weight: 600; }
  main { display: grid; grid-template-columns: 1.25fr 1fr; gap: 14px; padding: 14px; flex: 1; min-height: 0; }
  @media (max-width: 820px) { main { grid-template-columns: 1fr; } }
  .card { background: var(--panel); border: 1px solid var(--border-soft); border-radius: 14px; padding: 14px; display: flex; flex-direction: column; gap: 10px; }
  .stage-wrap { position: relative; width: 100%; aspect-ratio: 16 / 10; background: #040508; border-radius: 10px; overflow: hidden; border: 1px solid var(--accent-dim); }
  video { display: none; }
  #canvas { width: 100%; height: 100%; display: block; object-fit: cover; }
  .orb-stage {
    position: relative; width: 100%; height: 165px;
    background: radial-gradient(circle at center, #0e1017 0%, #040508 75%);
    border-radius: 10px; border: 1px solid var(--accent-dim); overflow: hidden;
  }
  #orb-canvas { width: 100%; height: 100%; display: block; }
  .orb-label {
    position: absolute; top: 8px; left: 10px;
    font-size: 11px; letter-spacing: 0.12em; font-weight: 700;
    color: var(--accent); text-transform: uppercase;
    background: rgba(6, 8, 12, 0.72); padding: 4px 9px; border-radius: 999px;
    border: 1px solid var(--accent-dim);
  }
  .orb-sub {
    position: absolute; bottom: 8px; left: 50%; transform: translateX(-50%);
    font-size: 11.5px; color: var(--muted); white-space: nowrap;
    background: rgba(6, 8, 12, 0.75); padding: 3px 10px; border-radius: 999px;
  }
  .hud-badge {
    position: absolute; top: 10px; left: 10px; background: rgba(8, 9, 13, 0.78);
    border: 1px solid var(--accent-dim); padding: 6px 11px; border-radius: 999px;
    font-size: 12px; color: var(--accent); font-weight: 600; backdrop-filter: blur(8px);
  }
  .toast {
    position: absolute; bottom: 10px; left: 50%; transform: translateX(-50%);
    background: rgba(12, 16, 22, 0.94); border: 1px solid var(--accent); color: #fff;
    padding: 6px 15px; border-radius: 999px; font-size: 12.5px; font-weight: 600;
    opacity: 0; transition: opacity 0.2s; pointer-events: none; white-space: nowrap;
  }
  .toast.show { opacity: 1; }
  .controls { display: flex; gap: 8px; flex-wrap: wrap; }
  button { cursor: pointer; border: none; border-radius: 9px; padding: 8px 13px; font-size: 12px; font-weight: 600; transition: transform 0.12s, background 0.2s; }
  button:active { transform: scale(0.97); }
  .btn-accent { background: var(--accent); color: #070a09; }
  .btn-ghost { background: var(--panel-2); color: var(--text); border: 1px solid var(--border-soft); }
  .btn-danger { background: rgba(248, 113, 113, 0.15); color: var(--danger); border: 1px solid rgba(248, 113, 113, 0.35); }
  .profile-tabs { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; }
  .profile-btn { background: var(--panel-2); color: var(--muted); border: 1px solid var(--border-soft); padding: 8px; border-radius: 9px; }
  .profile-btn.active { background: var(--accent-dim); color: var(--accent); border-color: var(--accent); }
  .section-title { font-size: 11px; text-transform: uppercase; letter-spacing: 0.1em; color: var(--accent); font-weight: 700; }
  .settings-scroll { overflow-y: auto; max-height: calc(100vh - 95px); display: flex; flex-direction: column; gap: 11px; padding-right: 4px; }
  .row { display: flex; align-items: center; justify-content: space-between; gap: 10px; font-size: 12.5px; }
  .row label { color: var(--text); }
  .row small { color: var(--muted); font-variant-numeric: tabular-nums; }
  select, input[type="range"] { background: var(--panel-2); color: var(--text); border: 1px solid var(--border-soft); border-radius: 7px; padding: 5px 8px; font-size: 12px; }
  select { max-width: 210px; width: 56%; }
  input[type="range"] { accent-color: var(--accent); padding: 0; width: 145px; }
  .toggles { display: flex; gap: 12px; flex-wrap: wrap; font-size: 12px; }
  .toggles label { display: flex; align-items: center; gap: 6px; cursor: pointer; }
  .toggles input { accent-color: var(--accent); }
</style>
</head>
<body>
<header>
  <div class="brand">
    <div id="orb-dot" class="orb-dot"></div>
    <span id="brand-title">J.A.R.V.I.S // GESTURE & DOOM CORE</span>
  </div>
  <div class="pills">
    <span id="persona-pill" class="pill accent">MODE: J.A.R.V.I.S</span>
    <span id="ws-pill" class="pill">Bridge: connecting...</span>
    <span id="fps-pill" class="pill">0 FPS</span>
  </div>
</header>

<main>
  <section class="card">
    <div class="stage-wrap">
      <video id="video" playsinline muted></video>
      <canvas id="canvas" width="640" height="480"></canvas>
      <div id="hud-badge" class="hud-badge">Loading MediaPipe model...</div>
      <div id="toast" class="toast">Ready</div>
    </div>

    <div class="orb-stage">
      <canvas id="orb-canvas" width="540" height="165"></canvas>
      <div id="orb-label" class="orb-label">CORE: J.A.R.V.I.S (GOLD)</div>
      <div id="orb-sub" class="orb-sub">Snap fingers to shatter orb • Then close open palm into fist for DOOM</div>
    </div>

    <div class="controls">
      <button id="toggle-btn" class="btn-accent">Pause Tracking</button>
      <button id="restore-jarvis-btn" class="btn-ghost">Restore J.A.R.V.I.S</button>
      <button id="test-snap-btn" class="btn-ghost">Test Snap Blast</button>
      <button id="stop-btn" class="btn-danger">Stop Camera</button>
    </div>
  </section>

  <section class="card settings-scroll">
    <div class="section-title">Accessibility Profile</div>
    <div class="profile-tabs" id="profile-tabs">
      <button class="profile-btn" data-profile="media">Media</button>
      <button class="profile-btn" data-profile="air_mouse">Air Mouse</button>
      <button class="profile-btn" data-profile="slides">Slides</button>
    </div>

    <div class="row">
      <label for="pinch-mode">Pinch-Drag Motion</label>
      <select id="pinch-mode">
        <option value="scroll">Smooth Scroll</option>
        <option value="volume">Volume Up / Down</option>
        <option value="off">Disabled</option>
      </select>
    </div>

    <div class="toggles">
      <label><input type="checkbox" id="doom-gestures-enabled" /> Doom Snap + Fist</label>
      <label><input type="checkbox" id="swipes-enabled" /> Swipes</label>
      <label><input type="checkbox" id="mirror-camera" /> Mirror</label>
    </div>

    <div class="section-title">Precision & Guardrails</div>
    <div class="row">
      <label>Hold-to-Trigger <small id="hold-val">0.45s</small></label>
      <input type="range" id="hold-seconds" min="0.15" max="1.20" step="0.05" />
    </div>
    <div class="row">
      <label>Action Cooldown <small id="cool-val">1.00s</small></label>
      <input type="range" id="cooldown-seconds" min="0.30" max="2.50" step="0.10" />
    </div>
    <div class="row">
      <label>Air Mouse Speed <small id="smooth-val">0.30</small></label>
      <input type="range" id="air-mouse-smoothing" min="0.12" max="0.75" step="0.02" />
    </div>

    <div class="section-title">Gesture -> Action Remapping</div>
    <div id="mappings-list" style="display:flex; flex-direction:column; gap:7px;"></div>
  </section>
</main>

<script type="module">
import { FilesetResolver, GestureRecognizer } from "https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision/vision_bundle.mjs";

const HAND_CONNECTIONS = [
  [0,1],[1,2],[2,3],[3,4],[0,5],[5,6],[6,7],[7,8],
  [5,9],[9,10],[10,11],[11,12],[9,13],[13,14],[14,15],[15,16],
  [13,17],[17,18],[18,19],[19,20],[0,17]
];

class OneEuroFilter {
  constructor(minCutoff = 1.2, beta = 3.0, dCutoff = 1.0) {
    this.minCutoff = minCutoff; this.beta = beta; this.dCutoff = dCutoff;
    this.xPrev = null; this.dxPrev = 0; this.tPrev = null;
  }
  _alpha(cutoff, dt) { const tau = 1.0 / (2 * Math.PI * cutoff); return 1.0 / (1.0 + tau / dt); }
  filter(x, tSec) {
    if (this.tPrev === null) { this.xPrev = x; this.tPrev = tSec; return x; }
    const dt = Math.max(1 / 120, Math.min(0.2, tSec - this.tPrev));
    const dx = (x - this.xPrev) / dt;
    const ad = this._alpha(this.dCutoff, dt);
    const edX = ad * dx + (1 - ad) * this.dxPrev;
    const a = this._alpha(this.minCutoff + this.beta * Math.abs(edX), dt);
    const xHat = a * x + (1 - a) * this.xPrev;
    this.xPrev = xHat; this.dxPrev = edX; this.tPrev = tSec;
    return xHat;
  }
  reset() { this.tPrev = null; this.xPrev = null; this.dxPrev = 0; }
}

const video = document.getElementById("video");
const canvas = document.getElementById("canvas");
const ctx = canvas.getContext("2d");
const orbCanvas = document.getElementById("orb-canvas");
const octx = orbCanvas.getContext("2d");
const badge = document.getElementById("hud-badge");
const toastEl = document.getElementById("toast");
const orbDot = document.getElementById("orb-dot");
const brandTitle = document.getElementById("brand-title");
const personaPill = document.getElementById("persona-pill");
const orbLabel = document.getElementById("orb-label");
const orbSub = document.getElementById("orb-sub");
const wsPill = document.getElementById("ws-pill");
const fpsPill = document.getElementById("fps-pill");
const toggleBtn = document.getElementById("toggle-btn");
const stopBtn = document.getElementById("stop-btn");

window.addEventListener("error", (e) => {
  badge.textContent = `JS Error: ${e.message}`;
  orbDot.className = "orb-dot paused";
});

// =====================================================================
// WEB AUDIO SYNTH SFX (Shatter Blast + Doom Battleworld Bass Boom)
// =====================================================================
let audioCtx = null;
function ensureAudio() {
  if (!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
  if (audioCtx.state === "suspended") audioCtx.resume().catch(() => {});
  return audioCtx;
}

function playShatterSFX() {
  try {
    const ac = ensureAudio();
    const t = ac.currentTime;
    // Sub-bass shockwave
    const osc = ac.createOscillator();
    const gain = ac.createGain();
    osc.type = "sawtooth";
    osc.frequency.setValueAtTime(160, t);
    osc.frequency.exponentialRampToValueAtTime(32, t + 0.55);
    gain.gain.setValueAtTime(0.32, t);
    gain.gain.exponentialRampToValueAtTime(0.001, t + 0.6);
    osc.connect(gain).connect(ac.destination);
    osc.start(t); osc.stop(t + 0.62);

    // Metallic glass crack burst
    const bufSize = Math.floor(ac.sampleRate * 0.28);
    const buf = ac.createBuffer(1, bufSize, ac.sampleRate);
    const data = buf.getChannelData(0);
    for (let i = 0; i < bufSize; i++) data[i] = (Math.random() * 2 - 1) * Math.exp(-i / (bufSize * 0.22));
    const noise = ac.createBufferSource();
    noise.buffer = buf;
    const filter = ac.createBiquadFilter();
    filter.type = "highpass"; filter.frequency.value = 1800;
    const ng = ac.createGain(); ng.gain.value = 0.28;
    noise.connect(filter).connect(ng).connect(ac.destination);
    noise.start(t);
  } catch (_) {}
}

function playDoomIgniteSFX() {
  try {
    const ac = ensureAudio();
    const t = ac.currentTime;
    // Deep Latverian brass/sub-bass slam
    for (const freq of [55, 82.4, 110]) {
      const osc = ac.createOscillator();
      const gain = ac.createGain();
      osc.type = freq === 55 ? "sawtooth" : "triangle";
      osc.frequency.setValueAtTime(freq * 1.4, t);
      osc.frequency.exponentialRampToValueAtTime(freq, t + 0.45);
      const lp = ac.createBiquadFilter();
      lp.type = "lowpass"; lp.frequency.setValueAtTime(620, t); lp.frequency.exponentialRampToValueAtTime(180, t + 1.2);
      gain.gain.setValueAtTime(0.001, t);
      gain.gain.linearRampToValueAtTime(0.24, t + 0.04);
      gain.gain.exponentialRampToValueAtTime(0.001, t + 1.35);
      osc.connect(lp).connect(gain).connect(ac.destination);
      osc.start(t); osc.stop(t + 1.4);
    }
  } catch (_) {}
}

// =====================================================================
// DOOM ORB PARTICLE & BATTLEWORLD CONVERGENCE ENGINE
// =====================================================================
let orbState = "jarvis"; // "jarvis" | "shattered" | "doom"
let convergeProgress = 0; // 0 = wide open shattered, 1 = converged fist
let shockwave = 0;
let flashAlpha = 0;
const SHARDS = Array.from({ length: 28 }, (_, i) => {
  const angle = (i / 28) * Math.PI * 2 + (Math.random() - 0.5) * 0.35;
  const dist = 68 + Math.random() * 140;
  return {
    baseAngle: angle,
    orbitSpeed: (Math.random() > 0.5 ? 1 : -1) * (0.35 + Math.random() * 0.65),
    scatterDist: dist,
    x: 0, y: 0,
    size: 4 + Math.random() * 7,
    rot: Math.random() * Math.PI * 2,
    rotSpeed: (Math.random() - 0.5) * 3.0,
    sides: Math.random() > 0.45 ? 5 : 4,
  };
});

function applyPersonaUI(mode) {
  orbState = mode;
  document.body.classList.toggle("doom-theme", mode === "doom");
  if (mode === "doom") {
    brandTitle.textContent = "DOCTOR DOOM // LATVERIAN CORE";
    personaPill.textContent = "MODE: DOOM";
    orbLabel.textContent = "CORE: DOOM (EMERALD LOCKED)";
    orbSub.textContent = "DOOM MODE ACTIVE — Voice deepened. Say 'switch back to Jarvis' or click Restore.";
  } else if (mode === "shattered") {
    brandTitle.textContent = "J.A.R.V.I.S // CORE SHATTERED";
    personaPill.textContent = "MODE: SHATTERED";
    orbLabel.textContent = "SHARDS SUSPENDED";
    orbSub.textContent = "Show OPEN PALM facing camera, then crush into FIST to forge DOOM!";
  } else {
    brandTitle.textContent = "J.A.R.V.I.S // GESTURE & DOOM CORE";
    personaPill.textContent = "MODE: J.A.R.V.I.S";
    orbLabel.textContent = "CORE: J.A.R.V.I.S (GOLD)";
    orbSub.textContent = "Snap fingers to shatter orb • Then close open palm into fist for DOOM";
  }
}

function triggerOrbBlast(fromRemote = false) {
  if (orbState === "doom") return;
  applyPersonaUI("shattered");
  convergeProgress = 0;
  palmArmed = false;
  shockwave = 1.0;
  flashAlpha = 0.85;
  playShatterSFX();
  showToast("SNAP! ORB SHATTERED!");
  if (!fromRemote) sendWS({ type: "orb_event", event: "orb_blast" });
}

function triggerDoomMode(fromRemote = false) {
  applyPersonaUI("doom");
  convergeProgress = 1.0;
  palmArmed = false;
  shockwave = 1.0;
  flashAlpha = 0.95;
  playDoomIgniteSFX();
  showToast("DOOM MODE ACTIVATED!");
  if (!fromRemote) sendWS({ type: "orb_event", event: "doom_activate" });
}

function triggerJarvisRestore(fromRemote = false) {
  applyPersonaUI("jarvis");
  convergeProgress = 0;
  palmArmed = false;
  shockwave = 0.6;
  showToast("Restored J.A.R.V.I.S");
  if (!fromRemote) sendWS({ type: "orb_event", event: "jarvis_restore" });
}

function lerp(a, b, t) { return a + (b - a) * t; }

const ORB_SPARKS = Array.from({ length: 24 }, (_, i) => ({
  angle: (i / 24) * Math.PI * 2,
  speed: (i % 2 === 0 ? 1 : -1) * (0.45 + (i % 5) * 0.18),
  radius: 46 + (i % 7) * 8,
  tilt: 0.35 + (i % 4) * 0.14,
  size: 1.2 + (i % 3) * 0.7,
  phase: i * 1.3,
}));

function renderOrbStage(nowMs) {
  const t = nowMs * 0.001;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const rect = orbCanvas.getBoundingClientRect();
  const W = Math.max(1, Math.round(rect.width));
  const H = Math.max(1, Math.round(rect.height));
  const targetW = Math.round(W * dpr);
  const targetH = Math.round(H * dpr);
  if (orbCanvas.width !== targetW || orbCanvas.height !== targetH) {
    orbCanvas.width = targetW;
    orbCanvas.height = targetH;
  }

  octx.setTransform(dpr, 0, 0, dpr, 0, 0);
  octx.globalCompositeOperation = "source-over";
  octx.clearRect(0, 0, W, H);

  const cx = W / 2;
  const cy = H / 2;
  const isDoom = orbState === "doom";
  const greenMix = isDoom ? 1.0 : (orbState === "shattered" ? convergeProgress : 0.0);

  const r1 = Math.round(lerp(251, 34, greenMix));
  const g1 = Math.round(lerp(191, 224, greenMix));
  const b1 = Math.round(lerp(36, 118, greenMix));
  const rDeep = Math.round(lerp(146, 6, greenMix));
  const gDeep = Math.round(lerp(64, 95, greenMix));
  const bDeep = Math.round(lerp(14, 70, greenMix));
  const coreColor = `rgb(${r1}, ${g1}, ${b1})`;

  // Deep atmospheric aura
  const auraR = Math.min(W, H) * 0.95;
  const bgGrad = octx.createRadialGradient(cx, cy, 4, cx, cy, auraR);
  bgGrad.addColorStop(0, `rgba(${r1}, ${g1}, ${b1}, ${orbState === "shattered" ? 0.12 + convergeProgress * 0.30 : 0.28})`);
  bgGrad.addColorStop(0.5, `rgba(${rDeep}, ${gDeep}, ${bDeep}, 0.10)`);
  bgGrad.addColorStop(1, "rgba(0, 0, 0, 0)");
  octx.fillStyle = bgGrad;
  octx.fillRect(0, 0, W, H);

  if (orbState === "shattered") {
    const pullEase = convergeProgress * convergeProgress;
    const radiusScale = 1.0 - pullEase * 0.88;
    octx.globalCompositeOperation = "lighter";

    SHARDS.forEach((s, i) => {
      const ang = s.baseAngle + t * s.orbitSpeed * (1 + convergeProgress * 2.5);
      const r = s.scatterDist * radiusScale + Math.sin(t * 2.5 + i) * (4 * (1 - convergeProgress));
      const sx = cx + Math.cos(ang) * r;
      const sy = cy + Math.sin(ang) * (r * 0.44);

      if (convergeProgress > 0.1) {
        octx.strokeStyle = `rgba(${r1}, ${g1}, ${b1}, ${convergeProgress * 0.38})`;
        octx.lineWidth = 1;
        octx.beginPath();
        octx.moveTo(cx, cy);
        octx.lineTo(sx, sy);
        octx.stroke();
      }

      octx.save();
      octx.translate(sx, sy);
      octx.rotate(s.rot + t * s.rotSpeed);
      octx.beginPath();
      for (let k = 0; k < s.sides; k++) {
        const a = (k / s.sides) * Math.PI * 2;
        const px = Math.cos(a) * s.size;
        const py = Math.sin(a) * s.size;
        k === 0 ? octx.moveTo(px, py) : octx.lineTo(px, py);
      }
      octx.closePath();
      octx.fillStyle = coreColor;
      octx.shadowColor = coreColor;
      octx.shadowBlur = 10;
      octx.fill();
      octx.restore();
    });

    if (convergeProgress > 0.06) {
      const singR = 8 + convergeProgress * 34;
      const cg = octx.createRadialGradient(cx, cy, 1, cx, cy, singR);
      cg.addColorStop(0, "#ffffff");
      cg.addColorStop(0.4, coreColor);
      cg.addColorStop(1, "rgba(0, 0, 0, 0)");
      octx.fillStyle = cg;
      octx.beginPath();
      octx.arc(cx, cy, singR, 0, Math.PI * 2);
      octx.fill();
    }
    octx.globalCompositeOperation = "source-over";
  } else {
    const baseR = Math.min(H * 0.25, 40) * (1 + Math.sin(t * (isDoom ? 3.2 : 2.1)) * 0.035);

    // 1. Sleek segmented HUD telemetry rings (perfect circles, zero stretching)
    octx.save();
    octx.translate(cx, cy);
    for (let ring = 0; ring < 2; ring++) {
      octx.save();
      octx.rotate(t * (ring === 0 ? 0.35 : -0.52));
      const rRing = baseR + 13 + ring * 10;
      octx.strokeStyle = `rgba(${r1}, ${g1}, ${b1}, ${ring === 0 ? 0.38 : 0.20})`;
      octx.lineWidth = ring === 0 ? 1.4 : 1.0;
      octx.setLineDash(ring === 0 ? [24, 14, 6, 14] : [10, 18]);
      octx.beginPath();
      octx.arc(0, 0, rRing, 0, Math.PI * 2);
      octx.stroke();
      octx.restore();
    }
    octx.restore();

    // 2. Smooth volumetric plasma waves (replaces jagged zig-zags)
    octx.save();
    octx.globalCompositeOperation = "lighter";
    const layers = isDoom ? 3 : 2;
    for (let l = 0; l < layers; l++) {
      octx.beginPath();
      const segs = 72;
      for (let i = 0; i <= segs; i++) {
        const a = (i / segs) * Math.PI * 2;
        const w1 = Math.sin(a * 3 + t * (2.2 + l * 0.7) + l * 2.1);
        const w2 = Math.cos(a * 5 - t * (1.7 + l * 0.5) + l);
        const radius = baseR + 3 + l * 3.5 + (w1 * 3.2 + w2 * 2.0);
        const px = cx + Math.cos(a) * radius;
        const py = cy + Math.sin(a) * radius;
        i === 0 ? octx.moveTo(px, py) : octx.lineTo(px, py);
      }
      octx.closePath();
      octx.strokeStyle = `rgba(${r1}, ${g1}, ${b1}, ${0.32 - l * 0.08})`;
      octx.lineWidth = isDoom ? 2.0 : 1.4;
      octx.shadowColor = coreColor;
      octx.shadowBlur = 14;
      octx.stroke();
    }
    octx.restore();

    // 3. Dark obsidian-core sphere with glowing Fresnel energy rim
    const sphereGrad = octx.createRadialGradient(cx, cy, baseR * 0.12, cx, cy, baseR);
    if (isDoom) {
      sphereGrad.addColorStop(0, "rgba(220, 252, 231, 0.95)");
      sphereGrad.addColorStop(0.28, "rgba(16, 185, 129, 0.92)");
      sphereGrad.addColorStop(0.68, "rgba(4, 47, 36, 0.96)");
      sphereGrad.addColorStop(0.92, "rgba(52, 211, 153, 0.85)");
      sphereGrad.addColorStop(1, "rgba(16, 185, 129, 0)");
    } else {
      sphereGrad.addColorStop(0, "rgba(255, 251, 235, 0.98)");
      sphereGrad.addColorStop(0.32, "rgba(251, 191, 36, 0.94)");
      sphereGrad.addColorStop(0.72, "rgba(120, 53, 15, 0.92)");
      sphereGrad.addColorStop(0.94, "rgba(253, 224, 71, 0.80)");
      sphereGrad.addColorStop(1, "rgba(251, 191, 36, 0)");
    }
    octx.fillStyle = sphereGrad;
    octx.shadowColor = coreColor;
    octx.shadowBlur = isDoom ? 26 : 20;
    octx.beginPath();
    octx.arc(cx, cy, baseR, 0, Math.PI * 2);
    octx.fill();
    octx.shadowBlur = 0;

    // 4. Orbiting mystic sparks / embers
    octx.save();
    octx.globalCompositeOperation = "lighter";
    ORB_SPARKS.forEach((sp) => {
      const a = sp.angle + t * sp.speed * (isDoom ? 1.35 : 0.9);
      const sx = cx + Math.cos(a) * sp.radius;
      const sy = cy + Math.sin(a) * (sp.radius * sp.tilt);
      const alpha = 0.25 + 0.55 * (0.5 + 0.5 * Math.sin(t * 3 + sp.phase));
      octx.fillStyle = `rgba(${r1}, ${g1}, ${b1}, ${alpha})`;
      octx.beginPath();
      octx.arc(sx, sy, sp.size, 0, Math.PI * 2);
      octx.fill();
    });
    octx.restore();
  }

  // Expanding shockwave ring
  if (shockwave > 0.01) {
    octx.save();
    octx.globalCompositeOperation = "lighter";
    const swR = (1 - shockwave) * Math.min(W, H) * 0.9 + 16;
    octx.strokeStyle = `rgba(${r1}, ${g1}, ${b1}, ${shockwave})`;
    octx.lineWidth = 3.5 * shockwave;
    octx.beginPath();
    octx.arc(cx, cy, swR, 0, Math.PI * 2);
    octx.stroke();
    octx.restore();
    shockwave *= 0.91;
  }

  if (flashAlpha > 0.01) {
    octx.fillStyle = `rgba(${r1}, ${g1}, ${b1}, ${flashAlpha * 0.30})`;
    octx.fillRect(0, 0, W, H);
    flashAlpha *= 0.85;
  }

  requestAnimationFrame(renderOrbStage);
}
requestAnimationFrame(renderOrbStage);

// =====================================================================
// GESTURE, AIR MOUSE & DOOM SNAP/FIST RECOGNITION LOOP
// =====================================================================
let cfg = null;
let gesturesMeta = {};
let actionsMeta = {};
let presetsMeta = {};
let ws = null;
let recognizer = null;
let stream = null;
let paused = false;
let stopped = false;

const filterX = new OneEuroFilter(1.2, 3.0, 1.0);
const filterY = new OneEuroFilter(1.2, 3.0, 1.0);
let smoothX = 0.5, smoothY = 0.5, lastSentX = -1, lastSentY = -1;
let leftDown = false, pinchHolding = false, pinchStartMs = 0, rightClicked = false;
let pinchActive = false, pinchAnchorY = 0;
let candidateGesture = "", candidateSince = 0, cooldownUntil = 0;
let wristHistory = [];
let toastTimer = null, frameCount = 0, lastFpsAt = performance.now(), lastVideoTime = -1;

// Snap & Battleworld Fist Convergence state
let snapArmedUntil = 0;
let snapArmedMidWrist = 0;
let snapCooldownUntil = 0;
let palmArmed = false;
let lastSentConverge = -1;

function showToast(text) {
  toastEl.textContent = text;
  toastEl.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toastEl.classList.remove("show"), 1600);
}

function sendWS(obj) {
  if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(obj));
}

async function saveSettings(patch) {
  const res = await fetch("/api/settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (res.ok) { cfg = await res.json(); syncUI(); }
}

const mappingSelects = {};

function syncUI() {
  if (!cfg) return;
  document.querySelectorAll(".profile-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.profile === cfg.profile);
  });
  document.getElementById("pinch-mode").value = cfg.pinch_mode;
  document.getElementById("doom-gestures-enabled").checked = cfg.doom_gestures_enabled !== false;
  document.getElementById("swipes-enabled").checked = !!cfg.swipes_enabled;
  document.getElementById("mirror-camera").checked = !!cfg.mirror_camera;
  document.getElementById("hold-seconds").value = cfg.hold_seconds;
  document.getElementById("hold-val").textContent = `${Number(cfg.hold_seconds).toFixed(2)}s`;
  document.getElementById("cooldown-seconds").value = cfg.cooldown_seconds;
  document.getElementById("cool-val").textContent = `${Number(cfg.cooldown_seconds).toFixed(2)}s`;
  document.getElementById("air-mouse-smoothing").value = cfg.air_mouse_smoothing;
  document.getElementById("smooth-val").textContent = Number(cfg.air_mouse_smoothing).toFixed(2);
  for (const [gKey, sel] of Object.entries(mappingSelects)) {
    sel.value = (cfg.mappings && cfg.mappings[gKey]) || "none";
  }
}

function buildMappingsUI() {
  const list = document.getElementById("mappings-list");
  list.innerHTML = "";
  for (const [gKey, gLabel] of Object.entries(gesturesMeta)) {
    const row = document.createElement("div");
    row.className = "row";
    const lbl = document.createElement("label");
    lbl.textContent = gLabel;
    const sel = document.createElement("select");
    for (const [aKey, aLabel] of Object.entries(actionsMeta)) {
      const opt = document.createElement("option");
      opt.value = aKey; opt.textContent = aLabel;
      sel.appendChild(opt);
    }
    sel.addEventListener("change", () => saveSettings({ mappings: { [gKey]: sel.value } }));
    mappingSelects[gKey] = sel;
    row.append(lbl, sel);
    list.appendChild(row);
  }
}

function wireSettingsControls() {
  document.querySelectorAll(".profile-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = btn.dataset.profile;
      const preset = presetsMeta[p];
      if (!preset) return;
      saveSettings({
        profile: p,
        pinch_mode: preset.pinch_mode,
        swipes_enabled: preset.swipes_enabled,
        mappings: { ...preset.mappings },
      });
      showToast(`Profile: ${p.toUpperCase().replace("_", " ")}`);
    });
  });

  document.getElementById("pinch-mode").addEventListener("change", (e) => saveSettings({ pinch_mode: e.target.value }));
  document.getElementById("doom-gestures-enabled").addEventListener("change", (e) => saveSettings({ doom_gestures_enabled: e.target.checked }));
  document.getElementById("swipes-enabled").addEventListener("change", (e) => saveSettings({ swipes_enabled: e.target.checked }));
  document.getElementById("mirror-camera").addEventListener("change", (e) => saveSettings({ mirror_camera: e.target.checked }));

  document.getElementById("hold-seconds").addEventListener("input", (e) => { document.getElementById("hold-val").textContent = `${Number(e.target.value).toFixed(2)}s`; });
  document.getElementById("hold-seconds").addEventListener("change", (e) => saveSettings({ hold_seconds: Number(e.target.value) }));

  document.getElementById("cooldown-seconds").addEventListener("input", (e) => { document.getElementById("cool-val").textContent = `${Number(e.target.value).toFixed(2)}s`; });
  document.getElementById("cooldown-seconds").addEventListener("change", (e) => saveSettings({ cooldown_seconds: Number(e.target.value) }));

  document.getElementById("air-mouse-smoothing").addEventListener("input", (e) => { document.getElementById("smooth-val").textContent = Number(e.target.value).toFixed(2); });
  document.getElementById("air-mouse-smoothing").addEventListener("change", (e) => saveSettings({ air_mouse_smoothing: Number(e.target.value) }));

  document.getElementById("restore-jarvis-btn").addEventListener("click", () => { ensureAudio(); triggerJarvisRestore(false); });
  document.getElementById("test-snap-btn").addEventListener("click", () => {
    ensureAudio();
    if (orbState === "jarvis") triggerOrbBlast(false);
    else if (orbState === "shattered") triggerDoomMode(false);
    else triggerJarvisRestore(false);
  });

  toggleBtn.addEventListener("click", () => {
    ensureAudio();
    if (stopped) { startCamera(); return; }
    paused = !paused;
    if (paused && leftDown) { sendWS({ type: "left_up" }); leftDown = false; }
    pinchHolding = false;
    toggleBtn.textContent = paused ? "Resume Tracking" : "Pause Tracking";
    orbDot.className = paused ? "orb-dot paused" : "orb-dot active";
    badge.textContent = paused ? "PAUSED" : `PROFILE: ${cfg.profile.toUpperCase()}`;
  });

  stopBtn.addEventListener("click", shutdownCamera);
  window.addEventListener("pointerdown", () => ensureAudio(), { once: true });
}

function shutdownCamera() {
  stopped = true;
  if (leftDown) { sendWS({ type: "left_up" }); leftDown = false; }
  pinchHolding = false;
  if (stream) { stream.getTracks().forEach((t) => t.stop()); stream = null; }
  ctx.fillStyle = "#040508"; ctx.fillRect(0, 0, canvas.width, canvas.height);
  badge.textContent = "CAMERA STOPPED";
  orbDot.className = "orb-dot paused";
  toggleBtn.textContent = "Restart Camera";
  showToast("Webcam released");
}

function connectWS() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  ws = new WebSocket(`${proto}//${location.host}/ws`);
  ws.onopen = () => { wsPill.textContent = "Bridge: Connected"; wsPill.style.color = "#4ade80"; };
  ws.onclose = () => { wsPill.textContent = "Bridge: Reconnecting..."; wsPill.style.color = "#f87171"; setTimeout(connectWS, 1200); };
  ws.onmessage = (evt) => {
    const msg = JSON.parse(evt.data);
    if (msg.type === "settings") { cfg = msg.data; syncUI(); }
    else if (msg.type === "persona") {
      if (msg.mode === "doom") triggerDoomMode(true);
      else if (msg.mode === "shattered") triggerOrbBlast(true);
      else triggerJarvisRestore(true);
    } else if (msg.type === "toast") { showToast(msg.text); }
    else if (msg.type === "shutdown") { shutdownCamera(); setTimeout(() => window.close(), 250); }
  };
}

async function initRecognizer() {
  badge.textContent = "Loading MediaPipe WASM...";
  const vision = await FilesetResolver.forVisionTasks("https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision/wasm");
  try {
    recognizer = await GestureRecognizer.createFromOptions(vision, {
      baseOptions: { modelAssetPath: "/model/gesture_recognizer.task", delegate: "GPU" },
      runningMode: "VIDEO", numHands: 1,
      minHandDetectionConfidence: 0.55, minHandPresenceConfidence: 0.55, minTrackingConfidence: 0.55,
    });
  } catch (_) {
    recognizer = await GestureRecognizer.createFromOptions(vision, {
      baseOptions: { modelAssetPath: "/model/gesture_recognizer.task", delegate: "CPU" },
      runningMode: "VIDEO", numHands: 1,
    });
  }
}

async function startCamera() {
  stopped = false; paused = false;
  toggleBtn.textContent = "Pause Tracking";
  badge.textContent = "Requesting webcam...";
  stream = await navigator.mediaDevices.getUserMedia({ video: { width: 640, height: 480, frameRate: { ideal: 30 } }, audio: false });
  video.srcObject = stream;
  await video.play();
  canvas.width = video.videoWidth || 640;
  canvas.height = video.videoHeight || 480;
  orbDot.className = "orb-dot active";
  badge.textContent = `ACTIVE | ${cfg.profile.toUpperCase()}`;
}

function processFrame() {
  if (stopped || paused || !recognizer || !video.videoWidth || video.readyState < 2) return;
  if (video.currentTime === lastVideoTime) return;
  lastVideoTime = video.currentTime;

  const nowMs = performance.now();
  const now = nowMs / 1000;
  const mirror = !!cfg.mirror_camera;
  const w = canvas.width, h = canvas.height;

  ctx.save();
  if (mirror) { ctx.translate(w, 0); ctx.scale(-1, 1); }
  ctx.drawImage(video, 0, 0, w, h);
  ctx.restore();

  const res = recognizer.recognizeForVideo(video, nowMs);
  let holdProgress = 0;
  let statusText = `${cfg.profile.toUpperCase()} | ${orbState.toUpperCase()}`;

  if (res.landmarks && res.landmarks.length > 0) {
    const rawLm = res.landmarks[0];
    const lm = rawLm.map((p) => ({ x: mirror ? 1 - p.x : p.x, y: p.y, z: p.z }));
    const thumb = lm[4], index = lm[8], middle = lm[12], wrist = lm[0];

    const aspect = w / Math.max(1, h);
    const dist2D = (a, b) => Math.hypot((a.x - b.x) * aspect, a.y - b.y);
    const palmSize = Math.max(0.06, dist2D(lm[0], lm[9]));
    const pinchRatio = dist2D(thumb, index) / palmSize;
    const midPinchRatio = dist2D(thumb, middle) / palmSize;
    const midWristRatio = dist2D(middle, wrist) / palmSize;
    const avgTipWrist = (
      dist2D(lm[8], wrist) + dist2D(lm[12], wrist) + dist2D(lm[16], wrist) + dist2D(lm[20], wrist)
    ) / (4 * palmSize);

    const holdSec = Number(cfg.hold_seconds || 0.45);
    const coolSec = Number(cfg.cooldown_seconds || 1.0);
    const mappings = cfg.mappings || {};
    const topG = res.gestures?.[0]?.[0];
    const doomEnabled = cfg.doom_gestures_enabled !== false;

    // -----------------------------------------------------------------
    // 0. DOOM PROTOCOL: SNAP -> SHATTER, OPEN PALM -> FIST -> DOOM GREEN
    // -----------------------------------------------------------------
    let doomSequenceActive = false;
    if (doomEnabled && cfg.profile !== "air_mouse") {
      if (orbState === "jarvis" && nowMs >= snapCooldownUntil) {
        // Phase A: Thumb + Middle pressed together (cocked snap)
        if (midPinchRatio < 0.34) {
          snapArmedUntil = nowMs + 480;
          snapArmedMidWrist = midWristRatio;
        } else if (nowMs <= snapArmedUntil && midPinchRatio > 0.46) {
          // Phase B: Rapid release with middle finger flicking inward/down toward palm
          if (midWristRatio < snapArmedMidWrist - 0.14 || midWristRatio < 1.28) {
            snapArmedUntil = 0;
            snapCooldownUntil = nowMs + 1500;
            triggerOrbBlast(false);
          }
        }
      } else if (orbState === "shattered") {
        // Arm Battleworld pull when user holds an open palm facing camera
        if (!palmArmed && (avgTipWrist > 1.56 || (topG && topG.categoryName === "Open_Palm" && topG.score >= 0.55))) {
          palmArmed = true;
          showToast("Palm locked — now close into a FIST!");
        }
        if (palmArmed) {
          doomSequenceActive = true;
          const pull = Math.min(1, Math.max(0, (1.62 - avgTipWrist) / (1.62 - 0.98)));
          convergeProgress += (pull - convergeProgress) * 0.35;
          statusText = `FORGING DOOM (${Math.round(convergeProgress * 100)}%)`;

          if (Math.abs(convergeProgress - lastSentConverge) > 0.04) {
            sendWS({ type: "orb_event", event: "orb_converge", progress: Number(convergeProgress.toFixed(2)) });
            lastSentConverge = convergeProgress;
          }

          if (convergeProgress >= 0.88 || (topG && topG.categoryName === "Closed_Fist" && topG.score >= 0.58)) {
            triggerDoomMode(false);
            cooldownUntil = now + 1.2;
          }
        }
      }
    }

    // 1. Air Mouse Mode
    if (cfg.profile === "air_mouse") {
      const isFist = topG && topG.categoryName === "Closed_Fist" && topG.score >= 0.65;
      if (isFist) {
        if (leftDown) { sendWS({ type: "left_up" }); leftDown = false; }
        pinchHolding = false;
        statusText = "AIR MOUSE | PAUSED (FIST)";
      } else {
        const PRESS_RATIO = 0.29, RELEASE_RATIO = 0.40, FREEZE_RATIO = 0.44;
        if (pinchRatio < PRESS_RATIO) {
          if (!pinchHolding) { pinchHolding = true; pinchStartMs = nowMs; }
          else if (!leftDown && (nowMs - pinchStartMs) >= 320) {
            sendWS({ type: "left_down" }); leftDown = true; showToast("Dragging...");
          }
        } else if (pinchHolding && pinchRatio > RELEASE_RATIO) {
          if (leftDown) { sendWS({ type: "left_up" }); leftDown = false; showToast("Dropped"); }
          else { sendWS({ type: "left_click" }); showToast("Left Click"); }
          pinchHolding = false;
        }

        if (midPinchRatio < 0.30 && !pinchHolding && !leftDown) {
          if (!rightClicked) { sendWS({ type: "right_click" }); rightClicked = true; showToast("Right Click"); }
        } else if (midPinchRatio > 0.42) { rightClicked = false; }

        const freezeForClick = (pinchRatio < FREEZE_RATIO && !leftDown);
        if (!freezeForClick) {
          const m = Number(cfg.air_mouse_margin || 0.14);
          const steer = lm[5];
          const nx = Math.min(Math.max((steer.x - m) / Math.max(0.01, 1 - 2 * m), 0), 1);
          const ny = Math.min(Math.max((steer.y - m) / Math.max(0.01, 1 - 2 * m), 0), 1);
          const speed = Number(cfg.air_mouse_smoothing || 0.30);
          filterX.minCutoff = filterY.minCutoff = 0.6 + speed * 2.5;
          filterX.beta = filterY.beta = 1.0 + speed * 8.0;
          smoothX = filterX.filter(nx, now);
          smoothY = filterY.filter(ny, now);
          if (Math.hypot(smoothX - lastSentX, smoothY - lastSentY) > 0.0012) {
            sendWS({ type: "move", x: Number(smoothX.toFixed(4)), y: Number(smoothY.toFixed(4)) });
            lastSentX = smoothX; lastSentY = smoothY;
          }
        }
        statusText = leftDown ? "AIR MOUSE | DRAGGING" : (freezeForClick ? "AIR MOUSE | CLICK LOCK" : "AIR MOUSE | ACTIVE");
      }
    } else if (!doomSequenceActive) {
      if (leftDown) { sendWS({ type: "left_up" }); leftDown = false; }
      pinchHolding = false;

      if ((cfg.pinch_mode === "scroll" || cfg.pinch_mode === "volume") && pinchRatio < 0.33) {
        if (!pinchActive) { pinchActive = true; pinchAnchorY = index.y; }
        else {
          const dy = index.y - pinchAnchorY;
          if (Math.abs(dy) > 0.026) {
            if (cfg.pinch_mode === "scroll") { sendWS({ type: "wheel", delta: dy > 0 ? -180 : 180 }); statusText = "PINCH SCROLL"; }
            else { sendWS({ type: "action", action: dy > 0 ? "volume_down" : "volume_up" }); statusText = "PINCH VOLUME"; }
            pinchAnchorY = index.y;
          }
        }
      } else { pinchActive = false; }

      if (cfg.swipes_enabled && !pinchActive && now >= cooldownUntil) {
        wristHistory.push([now, wrist.x]);
        while (wristHistory.length && now - wristHistory[0][0] > 0.32) wristHistory.shift();
        if (wristHistory.length >= 5) {
          const dx = wristHistory[wristHistory.length - 1][1] - wristHistory[0][1];
          if (Math.abs(dx) > 0.25) {
            const action = mappings[dx > 0 ? "Swipe_Right" : "Swipe_Left"] || "none";
            if (action !== "none") {
              sendWS({ type: "action", action });
              cooldownUntil = now + coolSec;
              wristHistory = []; candidateGesture = "";
            }
          }
        }
      }
    }

    // 4. Discrete Hold-to-Trigger Gestures (skipped while actively forging Doom fist)
    const topName = topG ? topG.categoryName : "";
    const topScore = topG ? topG.score : 0;
    const mapped = mappings[topName] || "none";
    if (!doomSequenceActive && !pinchActive && !pinchHolding && !leftDown && topName && topName !== "None" && topScore >= 0.60 && mapped !== "none") {
      statusText = `${topName} (${Math.round(topScore * 100)}%)`;
      if (now >= cooldownUntil) {
        if (topName !== candidateGesture) { candidateGesture = topName; candidateSince = now; }
        const held = now - candidateSince;
        holdProgress = Math.min(1, held / Math.max(0.1, holdSec));
        if (held >= holdSec) {
          sendWS({ type: "action", action: mapped });
          cooldownUntil = now + coolSec;
          candidateGesture = ""; holdProgress = 0;
        }
      }
    } else {
      candidateGesture = ""; holdProgress = 0;
    }

    // Draw skeleton (gold in Jarvis, emerald green in Doom or while converging)
    const skelColor = (orbState === "doom" || doomSequenceActive) ? "rgba(34, 197, 94, 0.9)" : "rgba(234, 179, 8, 0.85)";
    ctx.strokeStyle = skelColor;
    ctx.lineWidth = 2;
    ctx.beginPath();
    for (const [a, b] of HAND_CONNECTIONS) {
      ctx.moveTo(lm[a].x * w, lm[a].y * h);
      ctx.lineTo(lm[b].x * w, lm[b].y * h);
    }
    ctx.stroke();

    lm.forEach((pt, idx) => {
      const highlight = (idx === 4 || idx === 5 || idx === 8 || idx === 12);
      ctx.beginPath();
      ctx.arc(pt.x * w, pt.y * h, highlight ? 5 : 2.5, 0, Math.PI * 2);
      ctx.fillStyle = idx === 5 ? "#4ade80" : (highlight ? (orbState === "doom" ? "#22c55e" : "#facc15") : "#f8fafc");
      ctx.fill();
    });

    if (holdProgress > 0.02) {
      const cx = lm[9].x * w, cy = lm[9].y * h;
      ctx.beginPath();
      ctx.arc(cx, cy, 34, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * holdProgress);
      ctx.strokeStyle = orbState === "doom" ? "#22c55e" : "#facc15";
      ctx.lineWidth = 5;
      ctx.stroke();
    }
  } else {
    candidateGesture = ""; pinchActive = false; pinchHolding = false;
    wristHistory = []; filterX.reset(); filterY.reset();
    if (leftDown) { sendWS({ type: "left_up" }); leftDown = false; }
  }

  badge.textContent = statusText;
  frameCount++;
  if (nowMs - lastFpsAt >= 1000) {
    fpsPill.textContent = `${frameCount} FPS`;
    frameCount = 0; lastFpsAt = nowMs;
  }
}

function startBackgroundTickLoop() {
  const blob = new Blob([`setInterval(() => postMessage(1), 33);`], { type: "application/javascript" });
  const worker = new Worker(URL.createObjectURL(blob));
  worker.onmessage = () => processFrame();
}

async function boot() {
  const res = await fetch("/api/config");
  const data = await res.json();
  cfg = data.settings;
  gesturesMeta = data.gestures;
  actionsMeta = data.actions;
  presetsMeta = data.presets;
  applyPersonaUI(data.persona || "jarvis");
  buildMappingsUI();
  wireSettingsControls();
  syncUI();
  connectWS();
  await initRecognizer();
  await startCamera();
  startBackgroundTickLoop();
}

boot().catch((err) => {
  console.error(err);
  badge.textContent = `Error: ${err.message}`;
  orbDot.className = "orb-dot paused";
});
</script>
</body>
</html>
"""


if __name__ == "__main__":
    print("=== J.A.R.V.I.S Milestone 2: Gesture, Accessibility & DOOM Core ===")
    print(start_gestures(profile="media"))
    print("\n1) Snap your fingers in front of the camera -> Orb shatters!")
    print("2) Hold up an OPEN PALM facing you, then crush it into a FIST -> DOOM MODE!")
    input("Press ENTER here when done to stop the bridge & release camera...")
    stop_gestures()