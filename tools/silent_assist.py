import ctypes
from ctypes import wintypes
import io
import json
import queue
import re
import threading
import time
import tkinter as tk

import pyperclip
from dotenv import load_dotenv
from google import genai
from google.genai import types
from PIL import ImageGrab

from tools import hud
from tools.brain import FALLBACK_MODEL, MODEL
from tools.lecture_tools import get_recent_audio_wav

load_dotenv()

assist_client = genai.Client(http_options=types.HttpOptions(timeout=35_000))

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
HOTKEY_ID = 101

_started = False
_busy_lock = threading.Lock()
_ui_queue: queue.Queue[tuple] = queue.Queue()
_active_hotkey_label = "Ctrl+Alt+Q"


def _capture_screen_small() -> bytes | None:
    try:
        img = ImageGrab.grab().convert("RGB")
        img.thumbnail((1100, 1100))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=70, optimize=True)
        return buf.getvalue()
    except Exception:
        return None


def _overlay_thread() -> None:
    """Dedicated Tk thread for a frameless, always-on-top, 100% silent dark-gold answer card."""
    root = tk.Tk()
    root.withdraw()

    card: dict[str, object] = {"win": None, "hide_job": None, "drag": (0, 0)}

    def hide_card() -> None:
        if card["hide_job"] is not None:
            try:
                root.after_cancel(card["hide_job"])
            except Exception:
                pass
            card["hide_job"] = None
        if card["win"] is not None:
            try:
                card["win"].destroy()
            except Exception:
                pass
            card["win"] = None

    def show_card(
        status: str,
        question: str,
        say_this: str,
        bullets: list[str],
        auto_hide_ms: int = 55_000,
    ) -> None:
        hide_card()

        win = tk.Toplevel(root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        try:
            win.attributes("-alpha", 0.94)
        except Exception:
            pass
        win.configure(bg="#f5b942")  # crisp 1px gold border

        inner = tk.Frame(win, bg="#0b0b0f", padx=16, pady=12)
        inner.pack(fill="both", expand=True, padx=1, pady=1)

        # Header bar (draggable)
        top = tk.Frame(inner, bg="#0b0b0f")
        top.pack(fill="x")

        title_lbl = tk.Label(
            top,
            text=f"J.A.R.V.I.S  //  {status}",
            fg="#f5b942",
            bg="#0b0b0f",
            font=("Consolas", 9, "bold"),
            anchor="w",
        )
        title_lbl.pack(side="left", fill="x", expand=True)

        def start_drag(ev) -> None:
            card["drag"] = (ev.x, ev.y)

        def on_drag(ev) -> None:
            dx, dy = card["drag"]
            win.geometry(f"+{win.winfo_x() + ev.x - dx}+{win.winfo_y() + ev.y - dy}")

        for widget in (top, title_lbl):
            widget.bind("<Button-1>", start_drag)
            widget.bind("<B1-Motion>", on_drag)

        if say_this:
            copy_btn = tk.Button(
                top,
                text="Copy",
                command=lambda: pyperclip.copy(say_this),
                fg="#111111",
                bg="#f5b942",
                activebackground="#ffd573",
                relief="flat",
                font=("Segoe UI", 8, "bold"),
                padx=8,
                pady=1,
                cursor="hand2",
            )
            copy_btn.pack(side="right", padx=(6, 0))

        close_btn = tk.Button(
            top,
            text="✕",
            command=hide_card,
            fg="#f5b942",
            bg="#1b1810",
            activebackground="#302815",
            activeforeground="#ffffff",
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            padx=6,
            pady=0,
            cursor="hand2",
        )
        close_btn.pack(side="right", padx=(6, 0))

        wrap = 420

        if question:
            tk.Label(
                inner,
                text="DETECTED QUESTION",
                fg="#a89364",
                bg="#0b0b0f",
                font=("Consolas", 8, "bold"),
                anchor="w",
            ).pack(fill="x", pady=(10, 2))
            tk.Label(
                inner,
                text=question,
                fg="#ffe8a8",
                bg="#0b0b0f",
                font=("Segoe UI", 10, "italic"),
                justify="left",
                anchor="w",
                wraplength=wrap,
            ).pack(fill="x")

        if say_this:
            tk.Label(
                inner,
                text="SAY THIS",
                fg="#4ade80",
                bg="#0b0b0f",
                font=("Consolas", 8, "bold"),
                anchor="w",
            ).pack(fill="x", pady=(10, 2))
            tk.Label(
                inner,
                text=say_this,
                fg="#ffffff",
                bg="#14131a",
                font=("Segoe UI", 11, "bold"),
                justify="left",
                anchor="w",
                wraplength=wrap - 16,
                padx=10,
                pady=8,
            ).pack(fill="x")

        if bullets:
            tk.Label(
                inner,
                text="FOLLOW-UP POINTS",
                fg="#a89364",
                bg="#0b0b0f",
                font=("Consolas", 8, "bold"),
                anchor="w",
            ).pack(fill="x", pady=(10, 2))
            bullet_text = "\n".join(f"• {b}" for b in bullets[:4])
            tk.Label(
                inner,
                text=bullet_text,
                fg="#e6dfd0",
                bg="#0b0b0f",
                font=("Segoe UI", 9),
                justify="left",
                anchor="w",
                wraplength=wrap,
            ).pack(fill="x")

        tk.Label(
            inner,
            text=f"Silent Mode • {_active_hotkey_label} to refresh • Esc or ✕ to hide",
            fg="#6e6553",
            bg="#0b0b0f",
            font=("Consolas", 8),
            anchor="w",
        ).pack(fill="x", pady=(10, 0))

        win.bind("<Escape>", lambda _e: hide_card())

        # Position cleanly in the bottom-right corner above the taskbar
        win.update_idletasks()
        w = max(460, win.winfo_reqwidth())
        h = win.winfo_reqheight()
        sw = win.winfo_screenwidth()
        sh = win.winfo_screenheight()
        x = max(16, sw - w - 24)
        y = max(16, sh - h - 68)
        win.geometry(f"{w}x{h}+{x}+{y}")

        card["win"] = win
        if auto_hide_ms > 0:
            card["hide_job"] = root.after(auto_hide_ms, hide_card)

    def poll_queue() -> None:
        try:
            while True:
                item = _ui_queue.get_nowait()
                action = item[0]
                if action == "show":
                    show_card(*item[1:])
                elif action == "hide":
                    hide_card()
        except queue.Empty:
            pass
        root.after(80, poll_queue)

    root.after(80, poll_queue)
    root.mainloop()


def _solve_silent_question(seconds: int = 45) -> None:
    if not _busy_lock.acquire(blocking=False):
        return
    try:
        _ui_queue.put((
            "show",
            "SILENT ASSIST",
            "Listening to the last 45 seconds of class & checking screen...",
            "",
            [],
            25_000,
        ))
        hud.log("Silent Assist triggered (no audio output)")

        wav_bytes, subject = get_recent_audio_wav(seconds=seconds)
        screen_bytes = _capture_screen_small()

        if not wav_bytes and not screen_bytes:
            _ui_queue.put((
                "show",
                "SILENT ASSIST",
                "No live lecture audio or screen captured.",
                "Start lecture recording first so I can hear your professor's last 45 seconds.",
                [],
                12_000,
            ))
            return

        parts: list = []
        if wav_bytes:
            prompt = (
                f"You are silently rescuing a college student during an online lecture ({subject}). "
                "Listen to the attached last 45 seconds of the professor's audio (which may mix English with Hindi/Marathi) "
                "and also check the attached screen slide if relevant.\n"
                "Identify the MOST RECENT question the professor asked (or if no explicit question was asked, "
                "identify the current concept being tested/discussed on screen or at the end of the clip).\n"
                "Return ONLY valid JSON with these exact keys:\n"
                '{"question": "1-line summary of the professor\'s question", '
                '"say_this": "Crisp, natural 2-3 sentence spoken answer the student can read aloud immediately", '
                '"key_points": ["short follow-up point 1", "short follow-up point 2", "short follow-up point 3"]}'
            )
            parts.append(prompt)
            parts.append(types.Part.from_bytes(data=wav_bytes, mime_type="audio/wav"))
            if screen_bytes:
                parts.append(types.Part.from_bytes(data=screen_bytes, mime_type="image/jpeg"))
        else:
            prompt = (
                "You are silently helping a college student during an online class. "
                "Lecture audio recording wasn't started yet, so look at the attached screen (slide, chat, or question) "
                "and answer the main question or concept currently visible.\n"
                "Return ONLY valid JSON with these exact keys:\n"
                '{"question": "Visible question/topic (audio recording not active)", '
                '"say_this": "Crisp, natural 2-3 sentence spoken answer ready to say aloud", '
                '"key_points": ["short point 1", "short point 2", "short point 3"]}'
            )
            parts.append(prompt)
            parts.append(types.Part.from_bytes(data=screen_bytes, mime_type="image/jpeg"))

        result = None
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
                response = assist_client.models.generate_content(
                    model=model,
                    contents=parts,
                    config=cfg,
                )
                raw = (response.text or "").strip()
                fence = re.search(r"```(?:json)?\s*(.*?)```", raw, flags=re.IGNORECASE | re.DOTALL)
                if fence:
                    raw = fence.group(1).strip()
                data = json.loads(raw)
                if isinstance(data, dict) and data.get("say_this"):
                    result = data
                    break
            except Exception as err:
                last_err = err
                print(f"  [Silent Assist {model} failed: {str(err)[:120]}]")
                if idx == 0:
                    time.sleep(0.3)

        if not result:
            _ui_queue.put((
                "show",
                "SILENT ASSIST ERROR",
                "Couldn't generate answer right now.",
                str(last_err)[:160],
                [],
                12_000,
            ))
            return

        q = str(result.get("question", "")).strip()
        ans = str(result.get("say_this", "")).strip()
        pts = [str(p).strip() for p in (result.get("key_points") or []) if str(p).strip()]

        mode_tag = "SILENT ANSWER" if wav_bytes else "SILENT ANSWER (SCREEN ONLY)"
        _ui_queue.put(("show", mode_tag, q, ans, pts, 60_000))
        hud.log("Silent answer displayed on screen")
        hud.set_subtitle(f"[SILENT] {ans[:140]}")
        print(f"\n  [Silent Assist] Q: {q}\n  [Silent Assist] Say: {ans}\n")
    finally:
        _busy_lock.release()


def _hotkey_listener() -> None:
    global _active_hotkey_label
    user32 = ctypes.windll.user32

    registered = False
    for vk, label in ((0x51, "Ctrl+Alt+Q"), (0x41, "Ctrl+Alt+A")):
        if user32.RegisterHotKey(None, HOTKEY_ID, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, vk):
            _active_hotkey_label = label
            registered = True
            break

    if not registered:
        print("  [Silent Assist] Could not register global hotkey (Ctrl+Alt+Q / Ctrl+Alt+A busy).")
        return

    print(f"  [Silent Assist] Silent lecture rescue ready on {_active_hotkey_label} (no voice output).")
    hud.log(f"Silent Assist hotkey: {_active_hotkey_label}")

    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
        if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
            threading.Thread(target=_solve_silent_question, daemon=True).start()


def start() -> None:
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_overlay_thread, daemon=True).start()
    threading.Thread(target=_hotkey_listener, daemon=True).start()


def show_silent_lecture_answer(seconds: int = 45) -> str:
    """Silently display the answer to the professor's last question on screen without reading it aloud.

    IMPORTANT: Do NOT speak or read the answer aloud after calling this tool — keep it completely silent on screen.

    Args:
        seconds: How many recent seconds of lecture audio to inspect (15 to 60)
    """
    threading.Thread(target=_solve_silent_question, args=(int(seconds),), daemon=True).start()
    return "Triggered the silent on-screen answer overlay. Do NOT speak the answer out loud; only acknowledge with 'On screen, Sir.' if asked verbally."


def hide_silent_answer() -> str:
    """Hide the floating silent answer card from the screen."""
    _ui_queue.put(("hide",))
    return "Cleared the silent answer card."


SILENT_ASSIST_TOOLS = {
    "show_silent_lecture_answer": show_silent_lecture_answer,
    "hide_silent_answer": hide_silent_answer,
}