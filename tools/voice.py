import asyncio
import hashlib
import os
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import edge_tts
import pygame
import pyttsx3

VOICE = "en-GB-RyanNeural"
RATE = "+5%"
PITCH = "-5Hz"

# Short fixed phrases that are downloaded once, then played from disk
CACHE_DIR = Path.home() / ".jarvis_voice_cache"
CACHED_PHRASES = {"Yes Sir?", "Bye Sir.", "Sorry Sir, something went wrong."}


def _clean(text: str) -> str:
    # Web addresses: say only the site name
    text = re.sub(r"https?://(www\.)?([\w-]+)\S*?(?=[.,!?]?(\s|$))", r"\2", text)
    # Markdown: headings, bullets, bold, italics, backticks
    text = re.sub(r"(?m)^\s*(#{1,6}|\*)\s+", "", text)
    text = re.sub(r"\*\*|`", "", text)
    text = re.sub(r"(?<!\w)\*(\S(?:[^*\n]*\S)?)\*(?!\w)", r"\1", text)
    # Emojis
    return re.sub(r"[\U00010000-\U0010ffff]", "", text).strip()


def _download(sentence: str, path: str) -> None:
    asyncio.run(edge_tts.Communicate(sentence, VOICE, rate=RATE, pitch=PITCH).save(path))


def _make_mp3(sentence: str, path: str) -> str:
    if sentence not in CACHED_PHRASES:
        _download(sentence, path)
        return path

    # Voice settings are part of the key, so changing them makes new audio
    key = hashlib.sha256(f"{VOICE}|{RATE}|{PITCH}|{sentence}".encode("utf-8")).hexdigest()
    cached = CACHE_DIR / f"{key}.mp3"
    if not cached.exists() or cached.stat().st_size == 0:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        partial = cached.with_suffix(".part")
        _download(sentence, str(partial))
        os.replace(partial, cached)  # never leaves a half-written mp3 behind
    return str(cached)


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