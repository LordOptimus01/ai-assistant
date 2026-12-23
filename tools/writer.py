import ctypes
import datetime
import re
import subprocess
import time
import urllib.parse
import webbrowser
from pathlib import Path

OUTPUT_DIR = Path(r"D:\Projects\JarvisBuilds")
ALLOWED = {".html", ".css", ".js", ".txt", ".md", ".py", ".csv", ".json"}
# Never type into these: pasted text could run as a command or change your code
BLOCKED_WINDOWS = ("powershell", "command prompt", "cmd.exe", "terminal", "pycharm", "ai-assistant")


def create_file(filename: str, content: str) -> str:
    """Create a file such as a web page, script or document, then show it.

    For a website, produce a premium, production-quality single index.html, never a basic demo:
    - Sticky navbar, bold hero, several rich sections and a detailed footer
    - A distinctive colour palette and Google Fonts, responsive on mobile
    - Smooth animations, hover effects and scroll reveals
    - Working JavaScript: search, filters, cart or forms as the site needs
    - Realistic content, no lorem ipsum and no placeholder sections
    - Tailwind or GSAP from a CDN is fine
    Keep the reply to the user short; put all the code in the file.

    Args:
        filename: File name with extension, for example index.html
        content: The full contents of the file
    """
    name = re.sub(r"[^\w.-]", "_", Path(filename).name)
    if Path(name).suffix.lower() not in ALLOWED:
        return f"Only these file types are allowed: {', '.join(sorted(ALLOWED))}"
    folder = OUTPUT_DIR / f"{datetime.datetime.now():%Y%m%d_%H%M%S_%f}"
    folder.mkdir(parents=True)
    path = folder / name
    path.write_text(content, encoding="utf-8")
    if path.suffix.lower() == ".html":
        webbrowser.open(path.as_uri())
    else:
        subprocess.Popen(["notepad", str(path)])  # shown, never run
    return f"Created {name}, saved in {path.parent} (inside D:\\Projects\\JarvisBuilds)."


def _window_title() -> str:
    user32 = ctypes.windll.user32
    buffer = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(user32.GetForegroundWindow(), buffer, 256)
    return buffer.value


def type_text(text: str) -> str:
    """Type text where the user's cursor is, such as a search bar, chat box or document.
    The user gets 5 seconds to click the right place. It does not press Enter.

    Args:
        text: The text to type
    """
    import pyautogui
    import pyperclip

    print("  Click where you want the text. Typing in 5 seconds...")
    time.sleep(5)
    title = _window_title()
    if any(word in title.lower() for word in BLOCKED_WINDOWS):
        return "Not typed: a code or terminal window was in front."
    previous = pyperclip.paste()
    try:
        pyperclip.copy(text.rstrip("\r\n"))
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.5)  # let the app read the clipboard before restoring it
    finally:
        pyperclip.copy(previous)
    return "Typed it. Check it, then press Enter yourself."


def draft_whatsapp(message: str, phone: str = "") -> str:
    """Prepare a WhatsApp message for the user to review and send.

    Args:
        message: The message text
        phone: Optional number with country code, for example 919876543210
    """
    digits = re.sub(r"\D", "", phone)
    webbrowser.open(f"https://wa.me/{digits}?text={urllib.parse.quote(message)}")
    return "WhatsApp draft opened. Pick the chat if needed, then press send."


def draft_email(subject: str, body: str, to: str = "") -> str:
    """Prepare an email in Gmail for the user to review and send.

    Args:
        subject: Email subject
        body: Email text
        to: Optional email address. Leave empty if unknown; never guess it.
    """
    query = urllib.parse.urlencode({"view": "cm", "fs": 1, "to": to, "su": subject, "body": body})
    webbrowser.open("https://mail.google.com/mail/?" + query)
    return "Email draft opened in Gmail. Check it, then press send."


WRITER = {f.__name__: f for f in (create_file, type_text, draft_whatsapp, draft_email)}
