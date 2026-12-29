import ctypes
from ctypes import wintypes
import struct
import time

_user32 = ctypes.WinDLL("user32", use_last_error=True)

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004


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


VK_MAP: dict[str, int] = {
    "backspace": 0x08, "bksp": 0x08, "bs": 0x08,
    "tab": 0x09,
    "enter": 0x0D, "return": 0x0D,
    "shift": 0x10, "lshift": 0xA0, "rshift": 0xA1,
    "ctrl": 0x11, "control": 0x11, "lctrl": 0xA2, "rctrl": 0xA3,
    "alt": 0x12, "menu": 0x12, "lalt": 0xA4, "ralt": 0xA5,
    "pause": 0x13, "capslock": 0x14, "caps": 0x14,
    "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, "spacebar": 0x20,
    "pageup": 0x21, "pgup": 0x21,
    "pagedown": 0x22, "pgdn": 0x22,
    "end": 0x23, "home": 0x24,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "printscreen": 0x2C, "prtsc": 0x2C,
    "insert": 0x2D, "ins": 0x2D,
    "delete": 0x2E, "del": 0x2E,
    "win": 0x5B, "windows": 0x5B, "super": 0x5B, "lwin": 0x5B, "rwin": 0x5C,
    "apps": 0x5D,
    "volumemute": 0xAD, "volumedown": 0xAE, "volumeup": 0xAF,
    "medianext": 0xB0, "mediaprev": 0xB1, "mediastop": 0xB2, "mediaplay": 0xB3,
    ";": 0xBA, "semicolon": 0xBA,
    "=": 0xBB, "equal": 0xBB, "plus": 0xBB,
    ",": 0xBC, "comma": 0xBC,
    "-": 0xBD, "minus": 0xBD,
    ".": 0xBE, "period": 0xBE, "dot": 0xBE,
    "/": 0xBF, "slash": 0xBF,
    "`": 0xC0, "grave": 0xC0, "backtick": 0xC0,
    "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
}
for _i in range(1, 13):
    VK_MAP[f"f{_i}"] = 0x6F + _i

EXTENDED_VKS = {
    0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,
    0x2C, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D, 0xA3, 0xA5,
}


def _send(*inputs: _INPUT) -> None:
    if not inputs:
        return
    arr = (_INPUT * len(inputs))(*inputs)
    _user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))


def _vk_event(vk: int, key_up: bool = False) -> _INPUT:
    flags = KEYEVENTF_KEYUP if key_up else 0
    if vk in EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    scan = _user32.MapVirtualKeyW(vk, 0)
    return _INPUT(
        type=INPUT_KEYBOARD,
        union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)),
    )


def _unicode_events(ch: str) -> list[_INPUT]:
    raw = ch.encode("utf-16-le")
    units = struct.unpack(f"<{len(raw) // 2}H", raw)
    events: list[_INPUT] = []
    for unit in units:
        events.append(
            _INPUT(
                type=INPUT_KEYBOARD,
                union=_INPUT_UNION(
                    ki=_KEYBDINPUT(wVk=0, wScan=unit, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)
                ),
            )
        )
        events.append(
            _INPUT(
                type=INPUT_KEYBOARD,
                union=_INPUT_UNION(
                    ki=_KEYBDINPUT(
                        wVk=0, wScan=unit, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0
                    )
                ),
            )
        )
    return events


def _resolve_vk(token: str) -> int:
    key = token.strip().lower().replace("_", "").replace(" ", "")
    if key in VK_MAP:
        return VK_MAP[key]
    if len(key) == 1:
        ch = key.upper()
        if "A" <= ch <= "Z" or "0" <= ch <= "9":
            return ord(ch)
        res = _user32.VkKeyScanW(ord(key))
        if res != -1:
            return res & 0xFF
    raise ValueError(f"Unknown key '{token}'")


def type_text_native(text: str, press_enter: bool = False) -> str:
    """Type any Unicode text into the currently focused window via Windows SendInput."""
    if not text and not press_enter:
        return "Nothing to type."

    time.sleep(0.08)
    for ch in text:
        if ch == "\r":
            continue
        if ch == "\n":
            _send(_vk_event(0x0D, False), _vk_event(0x0D, True))
        elif ch == "\t":
            _send(_vk_event(0x09, False), _vk_event(0x09, True))
        else:
            _send(*_unicode_events(ch))
        time.sleep(0.004)

    if press_enter:
        time.sleep(0.03)
        _send(_vk_event(0x0D, False), _vk_event(0x0D, True))

    preview = text.replace("\n", " ")[:48]
    suffix = " + Enter" if press_enter else ""
    return f"Typed '{preview}'{suffix}."


def press_key(keys: str, count: int = 1) -> str:
    """Press any single key or hotkey combo (e.g. 'enter', 'ctrl+s', 'alt+tab', 'win+d', 'ctrl+shift+t')."""
    if not keys or not keys.strip():
        return "No key specified."

    parts = [p for p in keys.replace(" ", "").split("+") if p]
    if keys.strip() == "+":
        parts = ["+"]
    try:
        vks = [_resolve_vk(p) for p in parts]
    except ValueError as err:
        return str(err)

    repeats = max(1, min(20, int(count)))
    time.sleep(0.06)
    for _ in range(repeats):
        for vk in vks:
            _send(_vk_event(vk, False))
            time.sleep(0.012)
        time.sleep(0.025)
        for vk in reversed(vks):
            _send(_vk_event(vk, True))
            time.sleep(0.012)
        if repeats > 1:
            time.sleep(0.05)

    times_str = f" x{repeats}" if repeats > 1 else ""
    return f"Pressed {keys.strip()}{times_str}."