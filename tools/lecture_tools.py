import collections
import datetime
import io
import queue
import re
import threading
import time
import wave
import webbrowser
from array import array
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types
from PIL import ImageGrab

from tools import hud
from tools.brain import FALLBACK_MODEL, MODEL
from tools.study_tools import STUDY_DIR, _wrap_study_page

try:
    import audioop
except ImportError:
    audioop = None

load_dotenv()

lecture_client = genai.Client(http_options=types.HttpOptions(timeout=180_000))

LECTURES_DIR = STUDY_DIR / "Lectures"
LAST_LECTURE_POINTER = LECTURES_DIR / ".last_lecture.txt"
TARGET_RATE = 16000
MAX_SLIDES = 10
ROLLING_BUFFER_SECONDS = 60


def _downsample_fallback(data: bytes, src_channels: int, src_rate: int) -> tuple[bytes, int]:
    """Pure-Python mono + downsample fallback when audioop isn't available (Python 3.13+)."""
    samples = array("h", data)
    if src_channels > 1:
        mono = array(
            "h",
            ((samples[i] + samples[i + 1]) // 2 for i in range(0, len(samples) - 1, src_channels)),
        )
    else:
        mono = samples

    step = max(1, round(src_rate / TARGET_RATE))
    if step > 1:
        mono = mono[::step]
        return mono.tobytes(), max(8000, src_rate // step)
    return mono.tobytes(), src_rate


class _LectureRecorder:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.active = False
        self.subject = ""
        self.topic = ""
        self.started_at = 0.0
        self.session_dir: Path | None = None
        self.wav_path: Path | None = None
        self.slides: list[Path] = []
        self._stop_event = threading.Event()
        self._audio_queue: queue.Queue[bytes | None] = queue.Queue()
        self._pa = None
        self._stream = None
        self._writer_thread: threading.Thread | None = None
        self._hud_thread: threading.Thread | None = None
        self._bytes_written = 0

        # Rolling buffer of the last 60s of mono PCM audio for instant Silent Assist
        self._recent_lock = threading.Lock()
        self._recent_chunks: collections.deque[bytes] = collections.deque()
        self._recent_bytes = 0
        self._out_rate = TARGET_RATE
        self._out_channels = 1

    def start(self, subject: str, topic: str) -> str:
        with self.lock:
            if self.active:
                mins = int((time.time() - self.started_at) // 60)
                return f"Already recording '{self.subject}' ({mins} min elapsed). Stop it first before starting another."

            try:
                import pyaudiowpatch as pyaudio
            except ImportError:
                return "Missing package: please run 'pip install PyAudioWPatch' in PyCharm terminal first."

            pa = pyaudio.PyAudio()
            try:
                wasapi_info = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
                default_speakers = pa.get_device_info_by_index(wasapi_info["defaultOutputDevice"])
                if not default_speakers.get("isLoopbackDevice"):
                    loopback_match = None
                    for dev in pa.get_loopback_device_info_generator():
                        if default_speakers["name"] in dev["name"]:
                            loopback_match = dev
                            break
                    if not loopback_match:
                        pa.terminate()
                        return "Could not find a Windows WASAPI loopback device for your current speakers/earphones."
                    default_speakers = loopback_match
            except Exception as err:
                pa.terminate()
                return f"Failed to initialize Windows audio loopback: {err}"

            src_rate = int(default_speakers["defaultSampleRate"])
            src_channels = max(1, int(default_speakers["maxInputChannels"]))
            if audioop:
                out_rate = TARGET_RATE
            else:
                step = max(1, round(src_rate / TARGET_RATE))
                out_rate = max(8000, src_rate // step) if step > 1 else src_rate
            out_channels = 1

            slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", f"{subject}_{topic}".lower()).strip("_")[:36] or "lecture"
            session_dir = LECTURES_DIR / f"{datetime.datetime.now():%Y%m%d_%H%M%S}_{slug}"
            session_dir.mkdir(parents=True, exist_ok=True)
            wav_path = session_dir / "lecture_audio.wav"

            self._stop_event.clear()
            self._audio_queue = queue.Queue()
            self._bytes_written = 0
            self.slides = []
            self.subject = subject.strip() or "College Lecture"
            self.topic = topic.strip()
            self.session_dir = session_dir
            self.wav_path = wav_path
            self.started_at = time.time()
            self._pa = pa
            self._out_rate = out_rate
            self._out_channels = out_channels

            with self._recent_lock:
                self._recent_chunks.clear()
                self._recent_bytes = 0

            max_recent_bytes = out_rate * out_channels * 2 * ROLLING_BUFFER_SECONDS

            def _writer_worker() -> None:
                ratecv_state = None
                with wave.open(str(wav_path), "wb") as wf:
                    wf.setnchannels(out_channels)
                    wf.setsampwidth(2)
                    wf.setframerate(out_rate)
                    while True:
                        chunk = self._audio_queue.get()
                        if chunk is None:
                            break
                        if audioop:
                            data = chunk
                            if src_channels == 2:
                                data = audioop.tomono(data, 2, 0.5, 0.5)
                            elif src_channels > 2:
                                samples = array("h", data)
                                data = array(
                                    "h",
                                    ((samples[i] + samples[i + 1]) // 2 for i in range(0, len(samples) - 1, src_channels)),
                                ).tobytes()
                            if src_rate != TARGET_RATE:
                                data, ratecv_state = audioop.ratecv(
                                    data, 2, 1, src_rate, TARGET_RATE, ratecv_state
                                )
                        else:
                            data, _ = _downsample_fallback(chunk, src_channels, src_rate)

                        wf.writeframes(data)
                        self._bytes_written += len(data)

                        with self._recent_lock:
                            self._recent_chunks.append(data)
                            self._recent_bytes += len(data)
                            while self._recent_bytes > max_recent_bytes and self._recent_chunks:
                                popped = self._recent_chunks.popleft()
                                self._recent_bytes -= len(popped)

            def _audio_cb(in_data, _frame_count, _time_info, _status):
                if not self._stop_event.is_set():
                    self._audio_queue.put(in_data)
                return (None, pyaudio.paContinue)

            def _hud_heartbeat() -> None:
                while not self._stop_event.wait(30):
                    mins = int((time.time() - self.started_at) // 60)
                    hud.log(f"Recording {self.subject}: {mins}m ({len(self.slides)} slides)")

            try:
                self._writer_thread = threading.Thread(target=_writer_worker, daemon=True)
                self._writer_thread.start()
                self._stream = pa.open(
                    format=pyaudio.paInt16,
                    channels=src_channels,
                    rate=src_rate,
                    frames_per_buffer=1024,
                    input=True,
                    input_device_index=default_speakers["index"],
                    stream_callback=_audio_cb,
                )
                self._stream.start_stream()
            except Exception as err:
                self._stop_event.set()
                self._audio_queue.put(None)
                pa.terminate()
                self._pa = None
                self._stream = None
                return f"Could not open system audio loopback stream: {err}"

            self.active = True
            self._hud_thread = threading.Thread(target=_hud_heartbeat, daemon=True)
            self._hud_thread.start()

            label = f"{self.subject} — {self.topic}" if self.topic else self.subject
            hud.log(f"Lecture recording started: {label}")
            hud.set_subtitle(f"REC // {label} (Ctrl+Alt+Q = Silent Answer)")
            print(f"  [Lecture] Capturing system audio from: {default_speakers['name']}")
            return (
                f"Now listening to your {label} lecture directly from system audio, Sir. "
                "Say 'standby' to keep me quiet during class, press Ctrl+Alt+Q anytime for a silent on-screen answer, "
                "and say 'stop the lecture and make notes' when class ends."
            )

    def get_recent_wav(self, seconds: int = 45) -> tuple[bytes | None, str]:
        """Snapshot the last N seconds of live lecture audio into an in-memory WAV without stopping recording."""
        with self._recent_lock:
            if not self._recent_chunks:
                return None, self.subject
            target_bytes = self._out_rate * self._out_channels * 2 * max(5, min(60, seconds))
            collected = []
            size = 0
            for chunk in reversed(self._recent_chunks):
                collected.append(chunk)
                size += len(chunk)
                if size >= target_bytes:
                    break
            collected.reverse()
            pcm = b"".join(collected)
            rate = self._out_rate
            ch = self._out_channels

        if len(pcm) < 3200:
            return None, self.subject

        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(ch)
            wf.setsampwidth(2)
            wf.setframerate(rate)
            wf.writeframes(pcm)
        label = f"{self.subject} ({self.topic})" if self.topic else (self.subject or "College Lecture")
        return buf.getvalue(), label

    def capture_slide(self, note: str = "") -> str:
        with self.lock:
            if not self.active or not self.session_dir:
                return "No lecture is being recorded right now, Sir."
            if len(self.slides) >= MAX_SLIDES:
                return f"Already captured the maximum of {MAX_SLIDES} slides for this lecture."
            idx = len(self.slides) + 1
            path = self.session_dir / f"slide_{idx:02d}.jpg"
            try:
                img = ImageGrab.grab().convert("RGB")
                img.thumbnail((1400, 1400))
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=78, optimize=True)
                path.write_bytes(buf.getvalue())
                self.slides.append(path)
            except Exception as err:
                return f"Couldn't capture the slide: {err}"

            hud.log(f"Captured slide #{idx}" + (f" ({note[:24]})" if note else ""))
            return f"Captured slide {idx}, Sir. I'll include it in your lecture notes."

    def status(self) -> str:
        with self.lock:
            if not self.active:
                return "No lecture recording is currently active, Sir."
            elapsed = int(time.time() - self.started_at)
            mins, secs = divmod(elapsed, 60)
            mb = self._bytes_written / (1024 * 1024)
            return (
                f"Recording '{self.subject}'"
                + (f" ({self.topic})" if self.topic else "")
                + f": {mins}m {secs}s elapsed, {mb:.1f} MB captured, {len(self.slides)} slide(s) saved."
            )

    def stop(self) -> tuple[Path, Path, str, str, list[Path], int]:
        with self.lock:
            if not self.active or not self.wav_path or not self.session_dir:
                raise RuntimeError("No active lecture recording to stop.")
            self.active = False
            self._stop_event.set()
            elapsed = int(time.time() - self.started_at)

            if self._stream is not None:
                try:
                    self._stream.stop_stream()
                    self._stream.close()
                except Exception:
                    pass
                self._stream = None

            self._audio_queue.put(None)
            if self._writer_thread is not None:
                self._writer_thread.join(timeout=5)
                self._writer_thread = None

            if self._pa is not None:
                try:
                    self._pa.terminate()
                except Exception:
                    pass
                self._pa = None

            return (
                self.session_dir,
                self.wav_path,
                self.subject,
                self.topic,
                list(self.slides),
                elapsed,
            )


_recorder = _LectureRecorder()


def get_recent_audio_wav(seconds: int = 45) -> tuple[bytes | None, str]:
    """Helper used by silent_assist.py to grab the last 45s of live lecture audio."""
    return _recorder.get_recent_wav(seconds=seconds)


def _strip_html(fragment: str) -> str:
    text = re.sub(r"</(p|li|h2|h3|tr|div)>", "\n", fragment, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _process_lecture_audio(
    audio_path: Path,
    output_dir: Path,
    subject: str,
    topic: str,
    slides: list[Path],
    duration_sec: int | None = None,
) -> str:
    if not audio_path.exists() or audio_path.stat().st_size < 4000:
        return (
            "The lecture audio file was nearly empty — make sure the lecture audio was actually playing "
            "through your default speakers or earphones while recording."
        )

    size_mb = audio_path.stat().st_size / (1024 * 1024)
    hud.log(f"Uploading lecture ({size_mb:.1f} MB)...")
    hud.set_subtitle(f"Uploading {size_mb:.1f} MB lecture audio to Gemini...")
    print(f"  [Lecture] Uploading {audio_path.name} ({size_mb:.1f} MB)...")

    uploaded = None
    try:
        uploaded = lecture_client.files.upload(file=str(audio_path))
        state_name = getattr(uploaded.state, "name", str(uploaded.state))
        while "PROCESSING" in state_name.upper():
            time.sleep(2)
            uploaded = lecture_client.files.get(name=uploaded.name)
            state_name = getattr(uploaded.state, "name", str(uploaded.state))
        if "FAILED" in state_name.upper():
            return "Gemini failed to process the uploaded lecture audio."

        slide_parts = [
            types.Part.from_bytes(data=p.read_bytes(), mime_type="image/jpeg")
            for p in slides[:MAX_SLIDES]
            if p.exists()
        ]

        label = f"{subject} — {topic}" if topic else subject
        prompt = (
            f"You are J.A.R.V.I.S, an expert engineering study partner analyzing a recorded online college lecture.\n"
            f"Subject / Topic: {label}\n"
            f"{f'Attached: {len(slide_parts)} captured lecture slide screenshot(s) in addition to the full audio.' if slide_parts else ''}\n\n"
            "Listen carefully to the entire lecture (even if the professor mixes English with Hindi/Marathi terms, "
            "write clear English study notes) and produce comprehensive, student-friendly notes with these exact sections:\n"
            "1. <h2>Lecture Summary</h2> — 5 to 7 crisp bullet points covering everything taught.\n"
            "2. <h2>Simple Explanation (Intuition First)</h2> — Explain the core concepts simply like a great tutor, "
            "using analogies and step-by-step logic.\n"
            "3. <h2>High-Yield Keywords</h2> — Inside <div class='keywords'><span class='kw'>...</span></div>.\n"
            "4. <h2>Detailed Exam Notes</h2> — Structured headings, crisp definitions, formulas, comparison tables, "
            "and Python examples if code/algorithms were discussed.\n"
            "5. <h2>Professor's Hints, Assignments &amp; Important Points</h2> — Anything emphasized for exams, "
            "assignments, deadlines, or 'important for viva' remarks (if none were mentioned, note 'None announced').\n"
            "6. <h2>Likely Viva &amp; Exam Questions</h2> — 6 to 8 Q&As using "
            "<details><summary>Question</summary><p>Model answer</p></details>.\n\n"
            "Output ONLY clean semantic HTML fragments (<h2>, <h3>, <p>, <ul>, <ol>, <table>, <pre><code>, "
            "<div class='keywords'>, <details>). Do NOT include <html>, <head>, <body>, or markdown code fences."
        )

        contents = [prompt, uploaded, *slide_parts]
        body_html = ""
        last_err = None

        for idx, model in enumerate((MODEL, FALLBACK_MODEL)):
            try:
                hud.log(f"Analyzing lecture with {model}...")
                hud.set_subtitle(f"Summarizing & writing notes with {model}...")
                print(f"  [Lecture] Generating notes with {model}...")
                cfg = (
                    types.GenerateContentConfig(
                        thinking_config=types.ThinkingConfig(thinking_level="low")
                    )
                    if model == MODEL
                    else types.GenerateContentConfig()
                )
                response = lecture_client.models.generate_content(
                    model=model,
                    contents=contents,
                    config=cfg,
                )
                raw = (response.text or "").strip()
                fence = re.search(r"```(?:html)?\s*(.*?)```", raw, flags=re.IGNORECASE | re.DOTALL)
                body_html = fence.group(1).strip() if fence else raw
                if body_html:
                    break
            except Exception as err:
                last_err = err
                print(f"  [Lecture {model} failed: {str(err)[:140]}]")
                if idx == 0:
                    time.sleep(0.5)

        if not body_html:
            return f"Sorry Sir, I recorded the lecture safely at {audio_path}, but note generation failed: {str(last_err)[:120]}"

        dur_label = (
            f"Duration: {duration_sec // 60}m {duration_sec % 60}s"
            if duration_sec is not None
            else f"Source: {audio_path.name}"
        )
        slide_label = f" | Slides: {len(slide_parts)}" if slide_parts else ""

        notes_html_path = output_dir / "lecture_notes.html"
        notes_txt_path = output_dir / "lecture_notes.txt"

        page = _wrap_study_page(
            badge="J.A.R.V.I.S // LECTURE NOTES & EXPLANATION",
            title=label,
            subtitle=f"{dur_label}{slide_label}",
            body_html=body_html,
        )
        notes_html_path.write_text(page, encoding="utf-8")

        plain_notes = f"LECTURE: {label}\n{dur_label}{slide_label}\n\n" + _strip_html(body_html)
        notes_txt_path.write_text(plain_notes, encoding="utf-8")

        LECTURES_DIR.mkdir(parents=True, exist_ok=True)
        LAST_LECTURE_POINTER.write_text(str(notes_txt_path), encoding="utf-8")

        webbrowser.open(notes_html_path.as_uri())
        hud.log(f"Lecture notes ready: {output_dir.name}")
        hud.set_subtitle(f"Lecture notes opened: {label}")
        print(f"  [Lecture] Saved notes to {notes_html_path}")

        return (
            f"Your lecture notes, explanation, and viva questions for '{label}' are ready and open in Chrome, Sir. "
            f"Saved in {output_dir}. Ask me to explain any part verbally or start a viva on this lecture whenever you're ready."
        )
    finally:
        if uploaded is not None:
            try:
                lecture_client.files.delete(name=uploaded.name)
            except Exception:
                pass


def start_lecture_recording(subject: str, topic: str = "") -> str:
    """Start recording an online college lecture directly from Windows system audio (works with earphones).

    Use this when the user says 'listen to my lecture', 'record my online class', or 'start lecture mode'.

    Args:
        subject: Subject name, for example 'Operating Systems', 'Data Structures', or 'DELD'
        topic: Optional chapter or topic name, for example 'Deadlocks' or 'AVL Trees'
    """
    return _recorder.start(subject=subject, topic=topic)


def capture_lecture_slide(note: str = "") -> str:
    """Capture a screenshot of the current lecture slide to include with the recorded lecture notes.

    Args:
        note: Optional short label for the slide, for example 'Banker algorithm table'
    """
    return _recorder.capture_slide(note=note)


def lecture_status() -> str:
    """Check whether Jarvis is currently recording a lecture, elapsed time, and captured slide count."""
    return _recorder.status()


def stop_lecture_and_summarize() -> str:
    """Stop recording the current online lecture, upload the audio and slides to Gemini,
    and generate a full summary, simple explanation, exam notes, and viva Q&A in Chrome.
    """
    try:
        session_dir, wav_path, subject, topic, slides, elapsed = _recorder.stop()
    except RuntimeError as err:
        return str(err)

    return _process_lecture_audio(
        audio_path=wav_path,
        output_dir=session_dir,
        subject=subject,
        topic=topic,
        slides=slides,
        duration_sec=elapsed,
    )


def summarize_lecture_file(file_path: str, subject: str = "Recorded Lecture", topic: str = "") -> str:
    """Summarize and create full study notes from an already-saved lecture audio or video file (.wav, .mp3, .m4a, .mp4).

    Args:
        file_path: Full path to the recorded lecture file on disk
        subject: Subject name for the notes header
        topic: Optional topic or chapter title
    """
    src = Path(file_path).expanduser().resolve()
    if not src.exists() or not src.is_file():
        return f"I couldn't find that file: {file_path}"
    if src.suffix.lower() not in (".wav", ".mp3", ".m4a", ".ogg", ".flac", ".aac", ".mp4", ".webm"):
        return f"Unsupported lecture file type '{src.suffix}'. Use wav, mp3, m4a, or mp4."

    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", f"{subject}_{topic or src.stem}".lower()).strip("_")[:36] or "lecture"
    out_dir = LECTURES_DIR / f"{datetime.datetime.now():%Y%m%d_%H%M%S}_{slug}"
    out_dir.mkdir(parents=True, exist_ok=True)
    return _process_lecture_audio(
        audio_path=src,
        output_dir=out_dir,
        subject=subject,
        topic=topic,
        slides=[],
    )


def get_last_lecture_notes() -> str:
    """Read the text of the most recently summarized lecture so Jarvis can explain concepts verbally
    or conduct an oral viva specifically on what the professor taught today.
    """
    if not LAST_LECTURE_POINTER.exists():
        return "I haven't summarized any lecture yet, Sir."
    path = Path(LAST_LECTURE_POINTER.read_text(encoding="utf-8").strip())
    if not path.exists():
        return "The last lecture notes file could not be found."
    text = path.read_text(encoding="utf-8", errors="replace")
    return text[:7000] + ("\n...[truncated]" if len(text) > 7000 else "")


LECTURE_TOOLS = {
    "start_lecture_recording": start_lecture_recording,
    "capture_lecture_slide": capture_lecture_slide,
    "lecture_status": lecture_status,
    "stop_lecture_and_summarize": stop_lecture_and_summarize,
    "summarize_lecture_file": summarize_lecture_file,
    "get_last_lecture_notes": get_last_lecture_notes,
}