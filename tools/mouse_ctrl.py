import ctypes
import io
import json
import os
import re
import time
from ctypes import wintypes
from typing import Any

from tools.logger import get_logger

log = get_logger("mouse_ctrl")

# ---- Win32 Constants ----
INPUT_MOUSE = 0

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

WHEEL_DELTA = 120

SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

_VISION_MODELS = ("gemini-3.8-flash", "gemini-3.5-flash-lite")

ULONG_PTR = ctypes.c_size_t


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("_u",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("_u", _INPUT_UNION),
    ]


_user32 = ctypes.windll.user32
_user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
_user32.SendInput.restype = wintypes.UINT
_user32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
_user32.GetCursorPos.restype = wintypes.BOOL
_user32.GetSystemMetrics.argtypes = [ctypes.c_int]
_user32.GetSystemMetrics.restype = ctypes.c_int
try:
    _user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    _user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
except AttributeError:
    pass


def _ensure_dpi_aware() -> None:
    """Align Win32 coordinates with physical pixels at 100%/125%/150% Windows scaling."""
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        _user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            _user32.SetProcessDPIAware()
        except Exception:
            pass


_ensure_dpi_aware()


def _hud_log(text: str) -> None:
    try:
        from tools import hud
        hud.log(text)
    except Exception:
        pass


def _virtual_bounds() -> tuple[int, int, int, int]:
    vx = _user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = _user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = max(1, _user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
    vh = max(1, _user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
    return vx, vy, vw, vh


def _primary_size() -> tuple[int, int]:
    return max(1, _user32.GetSystemMetrics(SM_CXSCREEN)), max(1, _user32.GetSystemMetrics(SM_CYSCREEN))


def _get_cursor_pos() -> tuple[int, int]:
    pt = _POINT()
    if _user32.GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return 0, 0


def _send_mouse(dx: int = 0, dy: int = 0, mouse_data: int = 0, flags: int = 0) -> bool:
    inp = _INPUT()
    inp.type = INPUT_MOUSE
    inp.mi = _MOUSEINPUT(
        dx=dx,
        dy=dy,
        mouseData=wintypes.DWORD(mouse_data & 0xFFFFFFFF),
        dwFlags=wintypes.DWORD(flags),
        time=0,
        dwExtraInfo=0,
    )
    sent = _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
    return sent == 1


def _move_abs(x: int, y: int) -> tuple[bool, int, int]:
    vx, vy, vw, vh = _virtual_bounds()
    tx = max(vx, min(vx + vw - 1, int(x)))
    ty = max(vy, min(vy + vh - 1, int(y)))
    nx = int(round((tx - vx) * 65535 / max(1, vw - 1)))
    ny = int(round((ty - vy) * 65535 / max(1, vh - 1)))
    ok = _send_mouse(
        dx=nx,
        dy=ny,
        flags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
    )
    return ok, tx, ty


def _button_flags(button: str) -> tuple[int, int]:
    b = button.strip().lower()
    if b in ("right", "r"):
        return MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
    if b in ("middle", "m"):
        return MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
    return MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP


def _click_current(button: str = "left", count: int = 1) -> bool:
    down, up = _button_flags(button)
    ok = True
    for i in range(max(1, count)):
        if not _send_mouse(flags=down):
            ok = False
        time.sleep(0.025)
        if not _send_mouse(flags=up):
            ok = False
        if i < count - 1:
            time.sleep(0.065)
    return ok


def _smooth_drag(x1: int, y1: int, x2: int, y2: int, button: str = "left", steps: int = 14) -> tuple[bool, int, int]:
    ok, sx, sy = _move_abs(x1, y1)
    if not ok:
        return False, sx, sy
    time.sleep(0.04)
    down, up = _button_flags(button)
    if not _send_mouse(flags=down):
        return False, sx, sy
    time.sleep(0.05)

    fx, fy = sx, sy
    for i in range(1, max(2, steps) + 1):
        t = i / max(2, steps)
        ix = int(round(x1 + (x2 - x1) * t))
        iy = int(round(y1 + (y2 - y1) * t))
        step_ok, fx, fy = _move_abs(ix, iy)
        ok = ok and step_ok
        time.sleep(0.015)

    time.sleep(0.04)
    ok = _send_mouse(flags=up) and ok
    return ok, fx, fy


def _get_api_key() -> str:
    key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
    if not key:
        try:
            import config
            key = getattr(config, "GEMINI_API_KEY", "") or ""
        except Exception:
            pass
    return key


def _extract_json(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            return json.loads(m.group(0))
        raise


def _vision_locate_element(target: str) -> tuple[bool, int, int, str]:
    """Capture primary monitor and ask Gemini Vision for the center coordinates of target UI element."""
    if not target.strip():
        return False, 0, 0, "No UI element description provided."

    api_key = _get_api_key()
    if not api_key:
        return False, 0, 0, "Missing GEMINI_API_KEY for screen-vision targeting."

    try:
        from PIL import Image, ImageGrab
    except ImportError:
        return False, 0, 0, "Pillow is required for screen-vision capture (pip install pillow)."

    try:
        from google import genai
        from google.genai import types
    except ImportError:
        return False, 0, 0, "google-genai SDK is not available."

    shot = ImageGrab.grab(all_screens=False).convert("RGB")
    orig_w, orig_h = shot.size

    send_img = shot
    if max(orig_w, orig_h) > 1440:
        ratio = 1440.0 / max(orig_w, orig_h)
        send_img = shot.resize((int(orig_w * ratio), int(orig_h * ratio)), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    send_img.save(buf, format="JPEG", quality=85)
    jpg_bytes = buf.getvalue()

    prompt = (
        f"Locate the exact clickable center of this UI element on the screenshot: {target!r}. "
        "Return ONLY valid JSON with normalized coordinates from 0 to 1000 relative to the image width and height: "
        '{"found": true, "x": <0-1000 int>, "y": <0-1000 int>, "label": "<short match description>"} '
        'If the element is not clearly visible, return {"found": false, "x": 0, "y": 0, "label": "not found"}.'
    )

    client = genai.Client(api_key=api_key)
    last_err = ""
    for model_name in _VISION_MODELS:
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=[
                    types.Part.from_bytes(data=jpg_bytes, mime_type="image/jpeg"),
                    prompt,
                ],
                config=types.GenerateContentConfig(temperature=0.0),
            )
            data = _extract_json(resp.text or "{}")
            if not data.get("found"):
                return False, 0, 0, f"Could not locate '{target}' on the current screen."
            nx = max(0.0, min(1000.0, float(data.get("x", 0))))
            ny = max(0.0, min(1000.0, float(data.get("y", 0))))
            px = int(round((nx / 1000.0) * max(1, orig_w - 1)))
            py = int(round((ny / 1000.0) * max(1, orig_h - 1)))
            label = str(data.get("label") or target)
            return True, px, py, label
        except Exception as err:
            last_err = str(err)
            log.warning("Vision locate failed on %s: %s", model_name, last_err[:120])
            continue

    return False, 0, 0, f"Vision targeting failed: {last_err[:120]}"


def desktop_mouse(
    action: str,
    target: str = "",
    x: int = -1,
    y: int = -1,
    to_x: int = -1,
    to_y: int = -1,
    amount: int = -3,
    button: str = "left",
) -> str:
    """Control the Windows mouse and click UI elements via screen vision.

    Chain with your keyboard tool to click an input box and then type into it.

    Args:
        action: One of: click, double_click, right_click, middle_click, move, drag, scroll, hscroll,
                position, screen_size, find, click_element, double_click_element, right_click_element
        target: Visual description of the UI element on screen (used by find / *_element actions)
        x: Target pixel X coordinate (-1 with y=-1 uses current cursor position)
        y: Target pixel Y coordinate (-1 with x=-1 uses current cursor position)
        to_x: Destination pixel X coordinate for drag
        to_y: Destination pixel Y coordinate for drag
        amount: Scroll wheel notches (positive=up/right, negative=down/left; default -3)
        button: Mouse button ('left', 'right', or 'middle')
    """
    act = action.strip().lower()

    if act in ("position", "cursor", "pos"):
        cx, cy = _get_cursor_pos()
        return f"Cursor position: ({cx}, {cy})."

    if act in ("screen_size", "resolution", "size"):
        pw, ph = _primary_size()
        vx, vy, vw, vh = _virtual_bounds()
        return f"Primary monitor: {pw}x{ph} | Virtual desktop: {vw}x{vh} starting at ({vx}, {vy})."

    if act in ("find", "locate", "point"):
        ok, px, py, label = _vision_locate_element(target)
        if not ok:
            return label
        moved, fx, fy = _move_abs(px, py)
        if not moved:
            return f"Located '{label}' at ({px}, {py}), but Windows blocked moving the cursor (check if window is elevated)."
        _hud_log(f"Mouse pointed at '{label}' ({fx}, {fy})")
        return f"Located '{label}' and moved cursor to ({fx}, {fy})."

    if act in ("click_element", "double_click_element", "right_click_element"):
        ok, px, py, label = _vision_locate_element(target)
        if not ok:
            return label
        moved, fx, fy = _move_abs(px, py)
        if not moved:
            return f"Located '{label}' at ({px}, {py}), but Windows blocked mouse input (elevated window?)."
        time.sleep(0.05)
        if act == "right_click_element":
            clicked = _click_current("right", 1)
            verb = "Right-clicked"
        elif act == "double_click_element":
            clicked = _click_current("left", 2)
            verb = "Double-clicked"
        else:
            clicked = _click_current(button or "left", 1)
            verb = "Clicked"
        if not clicked:
            return f"Moved to '{label}' ({fx}, {fy}), but click event failed."
        _hud_log(f"{verb} '{label}' at ({fx}, {fy})")
        return f"{verb} '{label}' at ({fx}, {fy})."

    if act == "move":
        if x == -1 and y == -1:
            return "Provide x and y coordinates (or use action='find' with target description)."
        ok, fx, fy = _move_abs(x, y)
        return f"Moved cursor to ({fx}, {fy})." if ok else "Failed to move cursor (UIPI/SendInput blocked)."

    if act in ("click", "double_click", "right_click", "middle_click"):
        if not (x == -1 and y == -1):
            moved, fx, fy = _move_abs(x, y)
            if not moved:
                return "Failed to move cursor before clicking (check if target window is elevated)."
            time.sleep(0.03)
        else:
            fx, fy = _get_cursor_pos()

        if act == "right_click":
            ok = _click_current("right", 1)
            verb = "Right-clicked"
        elif act == "middle_click":
            ok = _click_current("middle", 1)
            verb = "Middle-clicked"
        elif act == "double_click":
            ok = _click_current("left", 2)
            verb = "Double-clicked"
        else:
            ok = _click_current(button or "left", 1)
            verb = "Clicked"
        return f"{verb} at ({fx}, {fy})." if ok else "Mouse click blocked by Windows UIPI."

    if act == "drag":
        if to_x == -1 and to_y == -1:
            return "Provide to_x and to_y destination coordinates for drag."
        sx, sy = _get_cursor_pos() if (x == -1 and y == -1) else (x, y)
        ok, fx, fy = _smooth_drag(sx, sy, to_x, to_y, button=button or "left")
        return f"Dragged from ({sx}, {sy}) to ({fx}, {fy})." if ok else "Drag action blocked or partially failed."

    if act == "scroll":
        notches = int(amount if amount != 0 else -3)
        ok = _send_mouse(mouse_data=notches * WHEEL_DELTA, flags=MOUSEEVENTF_WHEEL)
        direction = "up" if notches > 0 else "down"
        return f"Scrolled {direction} by {abs(notches)} notches." if ok else "Scroll event failed."

    if act == "hscroll":
        notches = int(amount if amount != 0 else 3)
        ok = _send_mouse(mouse_data=notches * WHEEL_DELTA, flags=MOUSEEVENTF_HWHEEL)
        direction = "right" if notches > 0 else "left"
        return f"Scrolled {direction} by {abs(notches)} notches." if ok else "Horizontal scroll event failed."

    return f"Unknown desktop_mouse action '{action}'."


MOUSE_CTRL = {
    "desktop_mouse": desktop_mouse,
}