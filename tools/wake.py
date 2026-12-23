import json

import sounddevice as sd
from vosk import KaldiRecognizer, Model, SetLogLevel

SAMPLE_RATE = 16000
SetLogLevel(-1)  # hide Vosk's log messages
model = Model(lang="en-us")  # downloads a small model the first time


def wait_for_wake_word() -> str:
    recognizer = KaldiRecognizer(
        model, SAMPLE_RATE, '["hey jarvis", "goodbye jarvis", "bye jarvis", "[unk]"]'
    )
    print('Say "Hey Jarvis" (or "Bye Jarvis" to quit)...')
    with sd.RawInputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16") as stream:
        while True:
            data = bytes(stream.read(4000)[0])
            if recognizer.AcceptWaveform(data):
                text = json.loads(recognizer.Result()).get("text", "")
            else:
                text = json.loads(recognizer.PartialResult()).get("partial", "")

            # "bye jarvis" also matches "goodbye jarvis"
            if "bye jarvis" in text:
                recognizer.Reset()
                return "quit"
            if "hey jarvis" in text:
                recognizer.Reset()
                return "wake"