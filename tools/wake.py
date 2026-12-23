import json

import sounddevice as sd
from vosk import KaldiRecognizer, Model, SetLogLevel

SAMPLE_RATE = 16000
SetLogLevel(-1)  # hide Vosk's log messages
model = Model(lang="en-us")  # downloads a small model the first time


def wait_for_wake_word() -> str:
    recognizer = KaldiRecognizer(model, SAMPLE_RATE, '["hey jarvis", "goodbye jarvis", "[unk]"]')
    print('Say "Hey Jarvis" (or "Goodbye Jarvis" to quit)...')
    with sd.RawInputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16") as stream:
        while True:
            data = bytes(stream.read(4000)[0])
            if recognizer.AcceptWaveform(data):
                text = json.loads(recognizer.Result()).get("text", "")
                if "goodbye jarvis" in text:
                    return "quit"
                if "hey jarvis" in text:
                    return "wake"