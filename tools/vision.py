import io
import time

from google.genai import types
from PIL import ImageGrab

from tools.brain import FALLBACK_MODEL, MODEL, client

MAX_DIMENSION = 1280
VISION_PROMPT = (
    "You are looking at the user's current Windows desktop screen. "
    "Answer their question accurately and concisely based on what is visible. "
    "If there is code, a traceback, or an error message, read the exact error and explain the fix clearly. "
    "Keep the answer short and natural for voice playback unless the user asked for detail."
)


def _capture_screen_jpeg() -> bytes:
    img = ImageGrab.grab().convert("RGB")
    img.thumbnail((MAX_DIMENSION, MAX_DIMENSION))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=75, optimize=True)
    return buf.getvalue()


def look_at_screen(question: str) -> str:
    """Capture the user's current screen and answer a question about what is visible.

    Use this whenever the user asks about what is on their screen, wants help with an error
    or code currently open, asks you to read or summarize a visible window, or says "look at this".

    Args:
        question: What the user wants to know or debug about the current screen.
    """
    try:
        image_bytes = _capture_screen_jpeg()
    except Exception as err:
        return f"Sorry, I couldn't capture the screen: {err}"

    image_part = types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg")
    contents = [f"{VISION_PROMPT}\n\nUser's question: {question}", image_part]

    attempts = [MODEL, FALLBACK_MODEL]
    for idx, model in enumerate(attempts):
        try:
            response = client.models.generate_content(
                model=model,
                contents=contents,
                config=types.GenerateContentConfig(
                    thinking_config=types.ThinkingConfig(thinking_level="low"),
                ),
            )
            return response.text or "I saw your screen, but couldn't describe it clearly."
        except Exception as err:
            code = getattr(err, "code", None)
            busy = code in (429, 503) or any(c in str(err) for c in ("429", "503"))
            if not busy or idx == len(attempts) - 1:
                return f"Sorry, I couldn't analyze the screen right now: {err}"
            print(f"  [Vision {model} busy ({code or '429/503'}), switching to {attempts[idx + 1]}...]")
            time.sleep(0.5)

    return "Sorry, I couldn't analyze the screen right now."


VISION = {"look_at_screen": look_at_screen}