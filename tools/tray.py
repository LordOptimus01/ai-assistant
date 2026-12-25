import os
import threading
from pathlib import Path
from typing import Callable
from PIL import Image, ImageDraw
from config import BUILDS_DIR, PROJECTS_DIR

_icon = None
_on_show_hud: Callable[[], None] | None = None
_on_toggle_mute: Callable[[], bool] | None = None
_is_muted_fn: Callable[[], bool] | None = None
_on_quit: Callable[[], None] | None = None
_doom_mode = False


def _draw_orb_icon(muted: bool = False, doom: bool = False) -> Image.Image:
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    dc = ImageDraw.Draw(img)

    if doom:
        dc.ellipse((2, 2, size - 2, size - 2), fill=(4, 14, 8, 255), outline=(34, 197, 94, 235), width=3)
    else:
        dc.ellipse((2, 2, size - 2, size - 2), fill=(10, 8, 5, 255), outline=(245, 185, 66, 220), width=3)

    if muted:
        dim = (32, 92, 62, 255) if doom else (110, 85, 45, 255)
        dc.ellipse((16, 16, size - 16, size - 16), fill=dim)
        dc.line((14, 14, size - 14, size - 14), fill=(255, 77, 77, 255), width=6)
    elif doom:
        dc.ellipse((11, 11, size - 11, size - 11), fill=(16, 185, 129, 150))
        dc.ellipse((17, 17, size - 17, size - 17), fill=(34, 211, 118, 255))
        dc.ellipse((24, 24, size - 24, size - 24), fill=(209, 250, 229, 255))
    else:
        dc.ellipse((11, 11, size - 11, size - 11), fill=(255, 155, 20, 140))
        dc.ellipse((17, 17, size - 17, size - 17), fill=(255, 200, 55, 255))
        dc.ellipse((24, 24, size - 24, size - 24), fill=(255, 245, 200, 255))
    return img


def _open_folder(path: Path | str) -> None:
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    os.startfile(p)


def start(
    on_show_hud: Callable[[], None],
    on_toggle_mute: Callable[[], bool],
    is_muted_fn: Callable[[], bool],
    on_quit: Callable[[], None],
) -> None:
    global _icon, _on_show_hud, _on_toggle_mute, _is_muted_fn, _on_quit
    if _icon is not None:
        return

    try:
        import pystray
    except ImportError:
        print("  [Tray] pystray not installed — run 'pip install pystray' to enable the tray icon.")
        return

    _on_show_hud = on_show_hud
    _on_toggle_mute = on_toggle_mute
    _is_muted_fn = is_muted_fn
    _on_quit = on_quit

    def _toggle_mute(icon, _item):
        now_muted = _on_toggle_mute() if _on_toggle_mute else False
        name = "DOCTOR DOOM" if _doom_mode else "J.A.R.V.I.S"
        icon.icon = _draw_orb_icon(muted=now_muted, doom=_doom_mode)
        icon.title = f"{name} (Mic Muted)" if now_muted else f"{name} (Active)"
        icon.update_menu()

    def _mute_label(_item):
        muted = _is_muted_fn() if _is_muted_fn else False
        return "Unmute Mic" if muted else "Mute Mic"

    def _quit(_icon_ref, _item):
        if _on_quit:
            _on_quit()

    menu = pystray.Menu(
        pystray.MenuItem("Show / Restore HUD", lambda _i, _it: _on_show_hud(), default=True),
        pystray.MenuItem(_mute_label, _toggle_mute),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Open Projects Folder", lambda _i, _it: _open_folder(PROJECTS_DIR)),
        pystray.MenuItem("Open JarvisBuilds", lambda _i, _it: _open_folder(BUILDS_DIR)),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit J.A.R.V.I.S", _quit),
    )

    name = "DOCTOR DOOM" if _doom_mode else "J.A.R.V.I.S"
    _icon = pystray.Icon("jarvis", _draw_orb_icon(False, doom=_doom_mode), f"{name} (Active)", menu)
    threading.Thread(target=_icon.run, daemon=True).start()


def set_persona(mode: str) -> None:
    global _doom_mode
    _doom_mode = (mode.strip().lower() == "doom")
    if _icon is None:
        return
    muted = _is_muted_fn() if _is_muted_fn else False
    name = "DOCTOR DOOM" if _doom_mode else "J.A.R.V.I.S"
    _icon.icon = _draw_orb_icon(muted=muted, doom=_doom_mode)
    _icon.title = f"{name} (Mic Muted)" if muted else f"{name} (Active)"


def stop() -> None:
    global _icon
    if _icon is not None:
        try:
            _icon.stop()
        except Exception:
            pass
        _icon = None