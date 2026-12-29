import asyncio
import math
import queue
import threading
import time
from array import array

import sounddevice as sd
from dotenv import load_dotenv
from google import genai
from google.genai import types

try:
    import numpy as np
except ImportError:
    np = None

from config import LIVE_MODEL
from config import VOICE_NAME
from tools import hud
from tools.gestures import get_persona_mode, register_orb_listener
from tools.pro_tools import get_memory_context

load_dotenv()

# Live API requires v1beta on google-genai >= 3.0
live_client = genai.Client(http_options={"api_version": "v1beta"})

LIVE_MODEL = "gemini-4-live"
LIVE_FALLBACK = "gemini-3.8-live"
VOICE_NAME = "Charon"     # Deep calm male voice; swap to "Fenrir" or "Orus" if preferred
LANGUAGE_CODE = "en-GB"   # Crisp British J.A.R.V.I.S. accent

MIC_RATE = 16000
MIC_BLOCK = 1600          # 100ms chunks
SPEAKER_RATE = 24000
SPEAKER_BLOCK = 1200      # 50ms chunks

# Doctor Doom real-time voice tuning (adjust anytime)
DOOM_PITCH_FACTOR = 0.83
DOOM_BASS_BOOST = 0.30
DOOM_MASK_MIX = 0.0

_mic_muted = False
_sink_lock = threading.Lock()
_active_persona_sink: tuple[asyncio.AbstractEventLoop, asyncio.Queue[str]] | None = None


def _on_orb_event(event_name: str, _payload: dict) -> None:
    """Single module-level gesture hook so live sessions never leak listeners across reconnects."""
    if event_name not in ("doom_activate", "jarvis_restore"):
        return
    mode = "doom" if event_name == "doom_activate" else "jarvis"
    with _sink_lock:
        sink = _active_persona_sink
    if sink is not None:
        loop, q = sink
        if not loop.is_closed():
            loop.call_soon_threadsafe(q.put_nowait, ("persona", mode))


def send_text_to_live(text: str) -> bool:
    """Inject a typed HUD command or thermal note into an active Gemini Live session."""
    with _sink_lock:
        sink = _active_persona_sink
    if sink is None:
        return False
    loop, q = sink
    if loop.is_closed():
        return False
    loop.call_soon_threadsafe(q.put_nowait, ("text", text))
    return True


register_orb_listener(_on_orb_event)


def is_mic_muted() -> bool:
    return _mic_muted


def toggle_mic_mute() -> bool:
    global _mic_muted
    _mic_muted = not _mic_muted
    hud.log("Mic muted" if _mic_muted else "Mic unmuted")
    hud.set_subtitle("MIC MUTED (via Tray)" if _mic_muted else "Listening...")
    if _mic_muted:
        hud.set_audio_level(0.0)
    return _mic_muted


def _pcm_level(data: bytes, scale: float) -> float:
    if not data or len(data) < 2:
        return 0.0
    samples = array("h", data[: len(data) - (len(data) % 2)])
    if not samples:
        return 0.0
    return min(1.0, (sum(abs(s) for s in samples) / len(samples)) / scale)


def _drain_queue(q: queue.Queue) -> None:
    while True:
        try:
            q.get_nowait()
        except queue.Empty:
            break


class _DoomVoiceFX:
    """Real-time time-preserving pitch shifter (same speaking speed, deeper pitch) at 24 kHz."""

    def __init__(
        self,
        pitch_factor: float = DOOM_PITCH_FACTOR,
        bass_boost: float = DOOM_BASS_BOOST,
        mask_mix: float = DOOM_MASK_MIX,
    ) -> None:
        self.pitch_factor = max(0.72, min(0.96, float(pitch_factor)))
        self.bass_boost = max(0.0, min(0.6, float(bass_boost)))
        self.mask_mix = max(0.0, min(0.35, float(mask_mix)))
        self._win = 1440  # 60 ms crossfade window at 24 kHz (smooth for deep male vocals)
        self._hist_len = self._win + 2
        self._lp_win = 19
        self._d1 = 180    # ~7.5 ms iron-mask cavity tap
        self._d2 = 312    # ~13.0 ms secondary armor resonance
        self.reset()

    def reset(self) -> None:
        self._phasor = 0.0
        if np is not None:
            self._hist = np.zeros(self._hist_len, dtype=np.float32)
            self._lp_tail = np.zeros(self._lp_win - 1, dtype=np.float32)
            self._delay_tail = np.zeros(self._d2, dtype=np.float32)
        else:
            self._hist_py = [0.0] * self._hist_len
            self._lp_state = 0.0

    def process(self, data: bytes) -> bytes:
        usable = len(data) - (len(data) % 2)
        if usable < 2:
            return b""
        if np is not None:
            return self._process_numpy(data[:usable])
        return self._process_pure_python(data[:usable])

    def _process_numpy(self, data: bytes) -> bytes:
        x = np.frombuffer(data, dtype=np.int16).astype(np.float32)
        n = x.size
        if n == 0:
            return b""

        # 1. Dual-head overlapping delay pitch shifter (output length == input length = zero slowdown)
        h = self._hist_len
        w = self._win
        src = np.concatenate((self._hist, x, x[-1:]))

        step = (1.0 - self.pitch_factor) / w
        p1 = (self._phasor + np.arange(n, dtype=np.float64) * step) % 1.0
        p2 = (p1 + 0.5) % 1.0
        self._phasor = float((self._phasor + n * step) % 1.0)

        base_idx = h + np.arange(n, dtype=np.float64)
        pos1 = base_idx - p1 * w
        pos2 = base_idx - p2 * w

        i1 = pos1.astype(np.int32)
        f1 = (pos1 - i1).astype(np.float32)
        s1 = src[i1] * (1.0 - f1) + src[i1 + 1] * f1

        i2 = pos2.astype(np.int32)
        f2 = (pos2 - i2).astype(np.float32)
        s2 = src[i2] * (1.0 - f2) + src[i2 + 1] * f2

        # Raised-cosine Hann crossfade (w1 + w2 == 1.0 everywhere, 0.0 at wrap points)
        w1 = (0.5 - 0.5 * np.cos(2.0 * np.pi * p1)).astype(np.float32)
        y = s1 * w1 + s2 * (1.0 - w1)
        self._hist = src[n : n + h].copy()

        # 2. Warm chest bass shelf (stateful 19-tap low-pass)
        if self.bass_boost > 0.0:
            lp_src = np.concatenate((self._lp_tail, y))
            csum = np.empty(lp_src.size + 1, dtype=np.float32)
            csum[0] = 0.0
            np.cumsum(lp_src, out=csum[1:])
            low = (csum[self._lp_win :] - csum[: -self._lp_win]) / self._lp_win
            self._lp_tail = lp_src[-(self._lp_win - 1) :].copy()
            y = y + low * self.bass_boost

        # 3. Subtle Doctor Doom iron-mask resonance
        if self.mask_mix > 0.0:
            d_max = self._d2
            d_src = np.concatenate((self._delay_tail, y))
            tap1 = d_src[d_max - self._d1 : d_max - self._d1 + n]
            tap2 = d_src[0:n]
            self._delay_tail = d_src[-d_max:].copy()
            y = y + (tap1 * 0.65 + tap2 * 0.35) * self.mask_mix

        # 4. Soft limiter to prevent clipping
        y = np.tanh(y / 29500.0) * 29500.0
        return y.astype(np.int16).tobytes()

    def _process_pure_python(self, data: bytes) -> bytes:
        src_in = array("h", data)
        n = len(src_in)
        if n == 0:
            return b""
        h = self._hist_len
        w = self._win
        buf = self._hist_py + [float(s) for s in src_in] + [float(src_in[-1])]
        step = (1.0 - self.pitch_factor) / w
        ph = self._phasor
        lp = self._lp_state
        out = array("h")
        two_pi = 2.0 * math.pi

        for idx in range(n):
            p1 = ph
            p2 = (p1 + 0.5) % 1.0
            ph = (ph + step) % 1.0

            pos1 = (h + idx) - p1 * w
            pos2 = (h + idx) - p2 * w
            i1, i2 = int(pos1), int(pos2)
            s1 = buf[i1] + (buf[i1 + 1] - buf[i1]) * (pos1 - i1)
            s2 = buf[i2] + (buf[i2 + 1] - buf[i2]) * (pos2 - i2)

            w1 = 0.5 - 0.5 * math.cos(two_pi * p1)
            val = s1 * w1 + s2 * (1.0 - w1)
            lp += (val - lp) * 0.14
            val += lp * self.bass_boost
            out.append(int(max(-31000.0, min(31000.0, val))))

        self._phasor = ph
        self._lp_state = lp
        self._hist_py = buf[n : n + h]
        return out.tobytes()


async def _live_session_async(tools_map: dict, system_prompt: str, model: str) -> str:
    global _active_persona_sink

    state = {"exit_action": None, "ai_speaking": False, "tool_persona_until": 0.0}
    stop_event = asyncio.Event()
    fx_reset_event = threading.Event()
    mic_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=25)
    persona_queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
    speaker_queue: queue.Queue[bytes | None] = queue.Queue()
    loop = asyncio.get_running_loop()

    with _sink_lock:
        _active_persona_sink = (loop, persona_queue)

    # Session-control tools so you can pause or shut down naturally by voice
    def enter_standby() -> str:
        """Return to wake-word standby when the user says standby, go to sleep, or that's all for now."""
        state["exit_action"] = "standby"
        if get_persona_mode() == "doom":
            return "Confirm briefly in Doctor Doom's voice that Doom will retreat to standby until summoned."
        return "Confirm briefly to the user that you are entering standby mode."

    def shutdown_jarvis() -> str:
        """Completely shut down the assistant and close the HUD when the user says bye Jarvis, goodbye, exit, or shut down."""
        state["exit_action"] = "quit"
        if get_persona_mode() == "doom":
            return "Deliver a brief, dramatic Doctor Doom farewell before shutting down."
        return "Say a brief British goodbye to the user now."

    all_tools = {
        **tools_map,
        "enter_standby": enter_standby,
        "shutdown_jarvis": shutdown_jarvis,
    }

    declarations = [
        types.FunctionDeclaration.from_callable(client=live_client, callable=fn, use_json_schema=True)
        for fn in all_tools.values()
    ]

    saved_memory = get_memory_context()
    starting_doom = get_persona_mode() == "doom"
    doom_protocol_rules = (
        " PERSONA MODES: You support two locked modes — 'jarvis' (default) and 'doom' (Doctor Doom). "
        "While in DOOM mode, speak as Doctor Doom: commanding, regal, razor-sharp, slightly dramatic, confident, "
        "never subservient (do NOT call the user 'Sir' in Doom mode), yet still execute every PC, study, and coding tool faithfully. "
        "Stay LOCKED in Doom mode until the user explicitly asks to switch back to Jarvis or normal mode. "
        "If the user says 'switch back to Jarvis', 'restore Jarvis', or 'normal mode', call set_persona_mode(mode='jarvis') "
        "and immediately return to crisp British J.A.R.V.I.S. "
        "If the user asks to 'activate Doom mode' or 'switch to Doctor Doom', call set_persona_mode(mode='doom'). "
        + (
            "CURRENT ACTIVE MODE AT SESSION START: DOOM MODE IS LOCKED ON — speak as Doctor Doom immediately."
            if starting_doom
            else "CURRENT ACTIVE MODE AT SESSION START: J.A.R.V.I.S."
        )
    )

    live_instructions = (
            f"{system_prompt} "
            "You are J.A.R.V.I.S, a sharp, composed British desktop AI and personal study partner speaking in real time. "
            "Address the user as Sir when natural (except when in Doom mode). Keep spoken answers crisp and conversational. "
            "Always respond in English. "
            "When explaining study topics, teach interactively in clear small chunks and check understanding instead of giving long monologues. "
            "During a viva, ask one question at a time, wait for the answer, probe gently, and call study_partner(action='save_viva', ...) at the end. "
            "Before running a slow tool like building a project, researching, or preparing notes, give a quick one-line acknowledgment. "
            "If the user says 'standby', 'sleep', or 'that's all', call enter_standby. "
            "If the user says 'bye Jarvis', 'goodbye', 'exit', or 'shut down', call shutdown_jarvis."
            + doom_protocol_rules
            + (f"\n\n{saved_memory}" if saved_memory else "")
    )
    "During a viva, ask one question at a time, wait for the answer, probe gently, and call study_partner(action='save_viva', ...) at the end. "
    config = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=live_instructions,
        tools=[types.Tool(function_declarations=declarations)],
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=VOICE_NAME)
            ),
            language_code=LANGUAGE_CODE,
        ),
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        context_window_compression=types.ContextWindowCompressionConfig(
            sliding_window=types.SlidingWindow(),
        ),
    )

    def speaker_worker() -> None:
        doom_fx = _DoomVoiceFX()
        was_doom = False
        with sd.RawOutputStream(
            samplerate=SPEAKER_RATE,
            channels=1,
            dtype="int16",
            blocksize=SPEAKER_BLOCK,
        ) as out_stream:
            while True:
                chunk = speaker_queue.get()
                if chunk is None:
                    break
                if fx_reset_event.is_set():
                    doom_fx.reset()
                    fx_reset_event.clear()

                in_doom = get_persona_mode() == "doom"
                if in_doom:
                    out_chunk = doom_fx.process(chunk)
                    was_doom = True
                else:
                    if was_doom:
                        doom_fx.reset()
                        was_doom = False
                    out_chunk = chunk

                if out_chunk:
                    out_stream.write(out_chunk)
                    hud.set_audio_level(_pcm_level(out_chunk, 4200))
                if speaker_queue.empty():
                    hud.set_audio_level(0.0)

    def _enqueue_mic(data: bytes) -> None:
        if mic_queue.full():
            try:
                mic_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        mic_queue.put_nowait(data)

    def mic_callback(indata, _frames, _time_info, _status) -> None:
        if not stop_event.is_set():
            loop.call_soon_threadsafe(_enqueue_mic, bytes(indata))

    LONG_TOOLS = {
        "study_partner", "lecture_manager", "web_lookup", "dev_workspace",
        "build_project", "edit_last_build", "deep_research",
        "stop_lecture_and_summarize", "summarize_lecture_file", "prepare_study_notes",
    }
    async def handle_tool_calls(session, function_calls) -> None:
        responses = []
        for fc in function_calls:
            fn = all_tools.get(fc.name)
            args = dict(fc.args) if fc.args else {}
            print(f"  [Live Tool] {fc.name}({args})")
            hud.set_state("thinking")
            hud.log(f"Tool: {fc.name}")
            if fc.name == "set_persona_mode":
                state["tool_persona_until"] = time.monotonic() + 2.5
                fx_reset_event.set()
            timeout_sec = 180.0 if fc.name in LONG_TOOLS else 25.0
            try:
                if fn:
                    raw_res = await asyncio.wait_for(
                        asyncio.to_thread(fn, **args), timeout=timeout_sec
                    )
                    result = str(raw_res)
                else:
                    result = f"Unknown tool: {fc.name}"
            except asyncio.TimeoutError:
                result = f"Tool '{fc.name}' timed out after {int(timeout_sec)}s. Let the user know concisely."
            except Exception as err:
                result = f"Tool error: {err}"

            if len(result) > 2500:
                result = result[:2500] + "\n...[truncated for live voice]"

            hud.log(f"Done: {fc.name}")
            responses.append(
                types.FunctionResponse(
                    id=fc.id,
                    name=fc.name,
                    response={"result": result},
                )
            )
        if responses and not stop_event.is_set():
            await session.send_tool_response(function_responses=responses)

    async def persona_sync_loop(session) -> None:
        """React immediately when Snap + Fist, HUD buttons, or typed commands arrive."""
        while not stop_event.is_set():
            try:
                kind, payload = await asyncio.wait_for(persona_queue.get(), timeout=0.3)
            except asyncio.TimeoutError:
                continue

            if kind == "text":
                await session.send_realtime_input(text=payload)
                continue

            mode = payload
            fx_reset_event.set()
            if time.monotonic() < state["tool_persona_until"]:
                continue

            if mode == "doom":
                hud.log("Live voice shifted -> DOCTOR DOOM")
                await session.send_realtime_input(
                    text=(
                        "[SYSTEM OVERRIDE — DOOM PROTOCOL ENGAGED] "
                        "The user just shattered the gold orb and crushed their fist to forge the emerald Doctor Doom core. "
                        "Drop the J.A.R.V.I.S persona immediately and lock into Doctor Doom (commanding, regal, confident, "
                        "never call the user 'Sir') until told to restore Jarvis. "
                        "Announce Doom's arrival right now in one short, iconic sentence."
                    )
                )
            elif mode == "jarvis":
                hud.log("Live voice restored -> J.A.R.V.I.S")
                await session.send_realtime_input(
                    text=(
                        "[SYSTEM OVERRIDE — J.A.R.V.I.S RESTORED] "
                        "Doom mode has been disengaged and the gold core is back. "
                        "Return immediately to your crisp British J.A.R.V.I.S persona and briefly confirm you are back online, Sir."
                    )
                )

    async def send_mic_loop(session) -> None:
        while not stop_event.is_set():
            try:
                chunk = await asyncio.wait_for(mic_queue.get(), timeout=0.2)
            except asyncio.TimeoutError:
                continue
            if _mic_muted:
                hud.set_audio_level(0.0)
                continue
            if not state["ai_speaking"] and speaker_queue.empty():
                hud.set_audio_level(_pcm_level(chunk, 2400))
            await session.send_realtime_input(
                audio=types.Blob(data=chunk, mime_type=f"audio/pcm;rate={MIC_RATE}")
            )

    async def receive_loop(session) -> None:
        user_buf = ""
        ai_buf = ""
        while not stop_event.is_set():
            async for response in session.receive():
                if stop_event.is_set():
                    break

                if response.tool_call and response.tool_call.function_calls:
                    asyncio.create_task(
                        handle_tool_calls(session, response.tool_call.function_calls)

                    )
                    continue

                sc = response.server_content
                if not sc:
                    continue

                if sc.interrupted:
                    _drain_queue(speaker_queue)
                    fx_reset_event.set()
                    state["ai_speaking"] = False
                    ai_buf = ""
                    hud.set_audio_level(0.0)
                    hud.set_state("listening")
                    hud.log("Interrupted")
                    continue

                if sc.input_transcription and sc.input_transcription.text:
                    user_buf += sc.input_transcription.text
                    hud.set_subtitle(f"You: {user_buf.strip()}")

                if sc.output_transcription and sc.output_transcription.text:
                    ai_buf += sc.output_transcription.text
                    hud.set_subtitle(ai_buf.strip())

                if sc.model_turn and sc.model_turn.parts:
                    for part in sc.model_turn.parts:
                        if part.inline_data and part.inline_data.data:
                            if not state["ai_speaking"]:
                                state["ai_speaking"] = True
                                user_buf = ""
                                hud.set_state("speaking")
                            speaker_queue.put(part.inline_data.data)

                if sc.turn_complete:
                    if user_buf.strip():
                        print(f"You: {user_buf.strip()}")
                    if ai_buf.strip():
                        print(f"AI: {ai_buf.strip()}\n")
                    user_buf = ""
                    ai_buf = ""
                    state["ai_speaking"] = False
                    fx_reset_event.set()

                    if state["exit_action"]:
                        waited = 0.0
                        while not speaker_queue.empty() and waited < 6.0:
                            await asyncio.sleep(0.1)
                            waited += 0.1
                        await asyncio.sleep(0.35)
                        stop_event.set()
                        break

                    hud.set_state("listening")

    speaker_thread = threading.Thread(target=speaker_worker, daemon=True)
    speaker_thread.start()

    try:
        async with live_client.aio.live.connect(model=model, config=config) as session:
            hud.log(f"Live link active ({model})")
            hud.set_state("speaking")
            if starting_doom:
                await session.send_realtime_input(
                    text="Doom mode is already locked on. Greet the user immediately in one short Doctor Doom line and wait."
                )
            else:
                await session.send_realtime_input(
                    text="The user just called Hey Jarvis. Greet them immediately with 'Yes Sir?' and wait."
                )
            with sd.RawInputStream(
                samplerate=MIC_RATE,
                channels=1,
                dtype="int16",
                blocksize=MIC_BLOCK,
                callback=mic_callback,
            ):
                send_task = asyncio.create_task(send_mic_loop(session))
                recv_task = asyncio.create_task(receive_loop(session))
                persona_task = asyncio.create_task(persona_sync_loop(session))
                done, pending = await asyncio.wait(
                    {send_task, recv_task, persona_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                stop_event.set()
                for task in pending:
                    task.cancel()
                for task in done:
                    if not task.cancelled() and task.exception():
                        raise task.exception()
    finally:
        with _sink_lock:
            _active_persona_sink = None
        stop_event.set()
        speaker_queue.put(None)
        speaker_thread.join(timeout=2)
        hud.set_audio_level(0.0)

    return state["exit_action"] or "standby"


def run_live_session(tools_map: dict, system_prompt: str) -> str:
    """Start a real-time Gemini Live voice session. Returns 'standby' or 'quit'."""
    for idx, model in enumerate((LIVE_MODEL, LIVE_FALLBACK)):
        try:
            return asyncio.run(_live_session_async(tools_map, system_prompt, model))
        except Exception as err:
            print(f"  [Live {model} failed: {err}]")
            hud.log(f"Live fallback ({model})")
            if idx == 1:
                raise
    return "standby"