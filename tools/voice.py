import asyncio
import os
import re
import tempfile

import edge_tts
import pygame
import pyttsx3

VOICE = "en-GB-RyanNeural"
RATE = "+5%"
PITCH = "-5Hz"


def _natural(text: str) -> None:
    path = os.path.join(tempfile.gettempdir(), "assistant_voice.mp3")
    asyncio.run(edge_tts.Communicate(text, VOICE, rate=RATE, pitch=PITCH).save(path))
    pygame.mixer.init()
    try:
        pygame.mixer.music.load(path)
        pygame.mixer.music.play()
        while pygame.mixer.music.get_busy():
            pygame.time.wait(100)
    finally:
        pygame.mixer.quit()


def speak(text: str) -> None:
    # Don't read web addresses or emojis aloud
    text = re.sub(r"https?://(www\.)?([\w-]+)\S*?(?=[.,!?]?(\s|$))", r"\2", text)
    text = re.sub(r"[\U00010000-\U0010ffff]", "", text)
    try:
        _natural(text)
    except Exception as err:
        print(f"(Natural voice failed, using Windows voice: {err})")
        try:
            engine = pyttsx3.init()
            engine.say(text)
            engine.runAndWait()
        except Exception as fallback_err:
            print(f"(Voice error: {fallback_err})")