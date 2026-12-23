from array import array

import sounddevice as sd
import speech_recognition as sr

from tools import hud

SAMPLE_RATE = 16000
BLOCK = SAMPLE_RATE // 10      # 0.1 second chunks
SILENCE_TO_STOP = 1.2          # seconds of quiet that end your command
WAIT_FOR_SPEECH = 6            # give up if you say nothing
MAX_SECONDS = 30               # safety limit


def _loudness(data: bytes) -> float:
    samples = array("h", data)
    return sum(abs(s) for s in samples) / len(samples)


def listen() -> str:
    try:
        chunks = []
        started = False
        quiet = 0.0
        with sd.RawInputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16") as stream:
            # Measure background noise, so stay silent for this moment
            noise = sum(_loudness(bytes(stream.read(BLOCK)[0])) for _ in range(5)) / 5
            threshold = max(noise * 2.5, 200)
            print("Listening...")

            for i in range(MAX_SECONDS * 10):
                data = bytes(stream.read(BLOCK)[0])
                chunks.append(data)
                loud = _loudness(data)
                hud.set_audio_level(min(1.0, loud / 2200))
                if loud > threshold:
                    started = True
                    quiet = 0.0
                else:
                    quiet += 0.1
                if started and quiet >= SILENCE_TO_STOP:
                    break
                if not started and i >= WAIT_FOR_SPEECH * 10:
                    print("I didn't hear anything.")
                    return ""

        audio = sr.AudioData(b"".join(chunks), SAMPLE_RATE, 2)
        return sr.Recognizer().recognize_google(audio, language="en-IN")
    except sr.UnknownValueError:
        print("I couldn't understand that.")
    except Exception as err:
        print(f"(Mic error: {err})")
    finally:
        hud.set_audio_level(0.0)
    return ""