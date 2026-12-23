import asyncio
import os
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

import edge_tts
import pygame
import pyttsx3

VOICE = "en-GB-RyanNeural"
RATE = "+5%"
PITCH = "-5Hz"


def _clean(text: str) -> str:
    # Web addresses: say only the site name
    text = re.sub(r"https?://(www\.)?([\w-]+)\S*?(?=[.,!?]?(\s|$))", r"\2", text)
    # Markdown: headings, bullets, bold, italics, backticks
    text = re.sub(r"(?m)^\s*(#{1,6}|\*)\s+", "", text)
    text = re.sub(r"\*\*|`", "", text)
    text = re.sub(r"(?<!\w)\*(\S(?:[^*\n]*\S)?)\*(?!\w)", r"\1", text)
    # Emojis
    return re.sub(r"[\U00010000-\U0010ffff]", "", text).strip()


def _make_mp3(sentence: str, path: str) -> str:
    asyncio.run(edge_tts.Communicate(sentence, VOICE, rate=RATE, pitch=PITCH).save(path))
    return path


def _play(path: str) -> None:
    pygame.mixer.music.load(path)
    try:
        pygame.mixer.music.play()
        while pygame.mixer.music.get_busy():
            pygame.time.wait(50)
    finally:
        pygame.mixer.music.unload()


def speak(text: str) -> None:
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", _clean(text)) if s]
    if not sentences:
        return
    spoken = 0
    try:
        if not pygame.mixer.get_init():
            pygame.mixer.init()
        with tempfile.TemporaryDirectory() as folder, ThreadPoolExecutor(max_workers=1) as pool:
            def fetch(i):
                return pool.submit(_make_mp3, sentences[i], os.path.join(folder, f"{i}.mp3"))

            start = time.time()
            current = fetch(0)
            for i in range(len(sentences)):
                path = current.result()
                if i == 0:
                    print(f"  [Voice ready in {time.time() - start:.1f}s]")
                if i + 1 < len(sentences):
                    current = fetch(i + 1)  # download while this one plays
                _play(path)
                spoken += 1
    except Exception as err:
        print(f"(Natural voice failed, using Windows voice: {err})")
        try:
            engine = pyttsx3.init()
            engine.say(" ".join(sentences[spoken:]))
            engine.runAndWait()
        except Exception as fallback_err:
            print(f"(Voice error: {fallback_err})")
