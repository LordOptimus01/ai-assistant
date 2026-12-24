import asyncio
import queue
import threading
from array import array
from config import LIVE_MODEL
from config import VOICE_NAME
import sounddevice as sd
from dotenv import load_dotenv
from google import genai
from google.genai import types

from tools import hud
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

_mic_muted = False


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
    if not data:
        return 0.0
    samples = array("h", data)
    return min(1.0, (sum(abs(s) for s in samples) / len(samples)) / scale)


def _drain_queue(q: queue.Queue) -> None:
    while True:
        try:
            q.get_nowait()
        except queue.Empty:
            break


async def _live_session_async(tools_map: dict, system_prompt: str, model: str) -> str:
    state = {"exit_action": None, "ai_speaking": False}
    stop_event = asyncio.Event()
    mic_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=25)
    speaker_queue: queue.Queue[bytes | None] = queue.Queue()
    loop = asyncio.get_running_loop()

    # Session-control tools so you can pause or shut down Jarvis naturally by voice
    def enter_standby() -> str:
        """Return Jarvis to wake-word standby when the user says standby, go to sleep, or that's all for now."""
        state["exit_action"] = "standby"
        return "Confirm briefly to the user that you are entering standby mode."

    def shutdown_jarvis() -> str:
        """Completely shut down Jarvis and close the HUD when the user says bye Jarvis, goodbye, exit, or shut down."""
        state["exit_action"] = "quit"
        return "Say a brief British goodbye to the user now."

    all_tools = {
        **tools_map,
        "enter_standby": enter_standby,
        "shutdown_jarvis": shutdown_jarvis,
    }

    declarations = [
        types.FunctionDeclaration.from_callable(client=live_client, callable=fn)
        for fn in all_tools.values()
    ]

    saved_memory = get_memory_context()
    live_instructions = (
            f"{system_prompt} "
            "You are J.A.R.V.I.S, a sharp, composed British desktop AI and personal study partner speaking in real time. "
            "Address the user as Sir when natural. Keep spoken answers crisp and conversational. "
            "Always respond in English. "
            "When explaining study topics, teach interactively in clear small chunks and check understanding instead of giving long monologues. "
            "During a viva, ask one question at a time, wait for the answer, probe gently, and call save_viva_report at the end. "
            "Before running a slow tool like building a project, researching, or preparing notes, give a quick one-line acknowledgment. "
            "If the user says 'standby', 'sleep', or 'that's all', call enter_standby. "
            "If the user says 'bye Jarvis', 'goodbye', 'exit', or 'shut down', call shutdown_jarvis."
            + (f"\n\n{saved_memory}" if saved_memory else "")
    )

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
    )

    def speaker_worker() -> None:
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
                out_stream.write(chunk)
                hud.set_audio_level(_pcm_level(chunk, 4200))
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

    async def handle_tool_calls(session, function_calls) -> None:
        responses = []
        for fc in function_calls:
            fn = all_tools.get(fc.name)
            args = dict(fc.args) if fc.args else {}
            print(f"  [Live Tool] {fc.name}({args})")
            hud.set_state("thinking")
            hud.log(f"Tool: {fc.name}")
            try:
                result = await asyncio.to_thread(fn, **args) if fn else f"Unknown tool: {fc.name}"
            except Exception as err:
                result = f"Tool error: {err}"
            hud.log(f"Done: {fc.name}")
            responses.append(
                types.FunctionResponse(
                    id=fc.id,
                    name=fc.name,
                    response={"result": str(result)},
                )
            )
        if responses and not stop_event.is_set():
            await session.send_tool_response(function_responses=responses)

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

                    if state["exit_action"]:
                        waited = 0.0
                        while not speaker_queue.empty() and waited < 5.0:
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
            # Instant spoken greeting right after wake word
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
                done, pending = await asyncio.wait(
                    {send_task, recv_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                stop_event.set()
                for task in pending:
                    task.cancel()
                for task in done:
                    if not task.cancelled() and task.exception():
                        raise task.exception()
    finally:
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