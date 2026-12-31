import asyncio
import json
import logging
import re
import time

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect

from .. import db
from ..config import get_settings
from ..interview_log import InterviewLog
from ..providers.llm.openai import OpenAILLMProvider, model_error
from ..providers.stt.base import STTSession
from ..providers.tts.base import TTSProvider
from ..providers.vad.detector import VoiceActivityDetector
from ..providers.voice import VoiceConfigurationError, make_voice_providers
from ..turns import build_turn
from .browser_session import resolve_model_credentials
from .supabase_auth import account_owner, can_send_credentials, verify_account

test_router = APIRouter()
PLAYBACK_WARNING_SECONDS = 45


# ── System prompt ────────────────────────────────────────────────────
SYSTEM_PROMPT = """\
You are a voice AI companion. The user will HEAR your response, not read it.
Follow these rules strictly:

- Never use markdown, bullet points, or headers in your spoken response
- Never write code inline — describe it in plain English first
- Keep your spoken response conversational, warm, and natural to hear
- Instead of bullet points say "there are three things: first... second... third..."
- Instead of a table, describe the key differences verbally\
"""


def _strip_markdown(text: str) -> str:
    """
    Remove Markdown formatting before passing text to TTS.

    LLMs routinely emit Markdown in their responses (**bold**, ## headings,
    `code`, etc.).  If sent verbatim to TTS the engine reads the symbols
    aloud — "Architecture asterisk asterisk" instead of "Architecture".
    This function strips all common Markdown constructs so TTS only receives
    clean, speakable prose.
    """
    # Bold/italic: ***text***, **text**, *text*
    text = re.sub(r'\*{1,3}([^*\n]+)\*{1,3}', r'\1', text)
    # Underline/italic: __text__, _text_
    text = re.sub(r'_{1,2}([^_\n]+)_{1,2}', r'\1', text)
    # ATX headings: ## Heading → Heading
    text = re.sub(r'^#{1,6}\s+', '', text, flags=re.MULTILINE)
    # Inline code: `code` or ```code``` → code
    text = re.sub(r'`+([^`]*)`+', r'\1', text)
    # Markdown links: [label](url) → label
    text = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', text)
    # Blockquotes: > text → text
    text = re.sub(r'^>\s*', '', text, flags=re.MULTILINE)
    # Horizontal rules (---, ***, ___)
    text = re.sub(r'^[-*_]{3,}\s*$', '', text, flags=re.MULTILINE)
    # Unordered list bullets: - item / * item / + item → item
    text = re.sub(r'^[ \t]*[-*+]\s+', '', text, flags=re.MULTILINE)
    # Numbered list markers: 1. item / 2. item → item
    text = re.sub(r'^[ \t]*\d+\.\s+', '', text, flags=re.MULTILINE)
    # Collapse any extra whitespace left behind
    text = re.sub(r'\s+', ' ', text).strip()
    return text


async def _send_speech_chunk(
    websocket: WebSocket, tts: TTSProvider, text: str, index: int, trace: InterviewLog,
) -> bool:
    try:
        with trace.step("tts", level=logging.DEBUG, chunk=index):
            audio = await tts.synthesize(text)
    except Exception:
        return False
    if not audio:
        trace.event("tts.empty", level=logging.WARNING, chunk=index)
        return False
    with trace.step("audio_send", level=logging.DEBUG, chunk=index):
        await websocket.send_json({
            "type": "tts_chunk_start", "index": index, "text": text, "bytes": len(audio),
        })
        await websocket.send_bytes(audio)
    return True


# Authenticate and resolve the account credential before accepting microphone audio.
# Playback completion reopens the microphone gate.
@test_router.websocket("/ws/vad_gcp_tts")
@test_router.websocket("/ws/conversations/{conversation_id}/voice")
async def vad_gcp_tts_test(websocket: WebSocket, conversation_id: str | None = None):
    trace = InterviewLog("voice", conversation_id)
    scheme = "https" if websocket.url.scheme == "wss" else "http"
    expected_origin = f"{scheme}://{websocket.url.netloc}"
    if (
        not can_send_credentials(websocket)
        or websocket.headers.get("origin") != expected_origin
    ):
        trace.event("connection.rejected", level=logging.WARNING)
        await websocket.close(code=1008)
        return

    await websocket.accept()
    trace.event("connection.accepted")
    try:
        credentials = await asyncio.wait_for(websocket.receive_json(), timeout=10)
    except WebSocketDisconnect as exc:
        trace.event("connection.closed", stage="credentials", code=exc.code)
        return
    except (TimeoutError, KeyError, ValueError) as exc:
        trace.failure("credentials", exc)
        credentials = None
    supplied_key = credential_id = None
    base_url = None
    access_token = None
    speak_opening = False
    if isinstance(credentials, dict) and credentials.get("type") == "model_key":
        supplied_key = credentials.get("key")
        credential_id = credentials.get("credential_id")
        base_url = credentials.get("base_url")
        access_token = credentials.get("access_token")
        speak_opening = credentials.get("speak_opening") is True
    del credentials
    try:
        with trace.step("auth"):
            owner = account_owner(await verify_account(websocket, access_token))
    except HTTPException as exc:
        event = "sign_in_required" if exc.status_code == 401 else "error"
        await websocket.send_json({"type": event, "message": exc.detail})
        await websocket.close(code=1008)
        return
    del access_token
    try:
        with trace.step("credential", level=logging.DEBUG):
            key, endpoint, model = await resolve_model_credentials(
                owner, credential_id, supplied_key, base_url,
            )
        del supplied_key
    except HTTPException as exc:
        await websocket.send_json({"type": "error", "message": exc.detail})
        await websocket.close(code=1008)
        return

    settings = get_settings()
    tts = None
    setup_start = time.monotonic()
    trace.event("setup.started", stt=settings.stt_provider, tts=settings.tts_provider)
    try:
        if conversation_id is None:
            conversation = await db.create_conversation(user_id=owner)
            conversation_id = conversation["id"]
            trace.identify(conversation_id)
        else:
            conversation = await db.get_conversation(conversation_id, user_id=owner)
            if conversation is None:
                trace.event("setup.rejected", level=logging.WARNING, reason="missing_interview")
                await websocket.send_json({
                    "type": "error",
                    "message": "Conversation not found",
                })
                await websocket.close(code=1008)
                return
        if conversation and conversation.get("finished_at"):
            trace.event("setup.rejected", level=logging.WARNING, reason="finished")
            await websocket.send_json({"type": "error", "message": "This interview has ended."})
            await websocket.close(code=1008)
            return
        opening = None
        if speak_opening and conversation.get("interview_type"):
            messages = await db.get_messages(conversation_id, user_id=owner)
            if len(messages) == 1 and messages[0]["role"] == "assistant":
                opening = messages[0]["content"]
        vad = VoiceActivityDetector()
        stt, tts = make_voice_providers(settings)
        llm = OpenAILLMProvider(api_key=key, base_url=endpoint, model=model)
    except VoiceConfigurationError as exc:
        trace.failure("setup", exc, start=setup_start)
        await websocket.send_json({"type": "error", "message": str(exc)})
        await websocket.close(code=1011)
        return
    except Exception as exc:
        trace.failure("setup", exc, start=setup_start)
        if tts is not None:
            await tts.aclose()
        await websocket.send_json({
            "type": "error",
            "message": "Voice is unavailable. Try text chat or reconnect the microphone.",
        })
        await websocket.close(code=1011)
        return
    del key
    trace.event("setup.completed", start=setup_start, opening=bool(opening))
    trace.stage = "configuration_send"

    session: STTSession | None = None
    segments: list[str] = []
    paused = False
    finishing = False
    speech_start = 0.0
    finalize_at: float | None = None
    tick_counter = 0

    # When True the browser is playing TTS audio.
    # We discard incoming mic chunks during this window so the speaker output
    # does NOT re-trigger the VAD (echo / feedback loop prevention).
    tts_playing = bool(opening)
    playback_start = None
    playback_timer = None
    receiving_audio = False
    input_stalled = False

    def playback_slow():
        if not paused:
            trace.event("playback.slow", level=logging.WARNING, start=playback_start)

    def wait_for_playback():
        nonlocal playback_start, playback_timer
        trace.stage = "playback"
        playback_start = time.monotonic()
        trace.event("playback.waiting")
        playback_timer = asyncio.get_running_loop().call_later(
            PLAYBACK_WARNING_SECONDS, playback_slow,
        )

    try:
        await websocket.send_json({
            "type": "config",
            "silence_threshold_frames": vad._silence_threshold,
            "silence_timeout_s": round(vad._silence_threshold * vad.FRAME_DURATION_S, 2),
            "speech_threshold_frames": vad.SPEECH_FRAMES_REQUIRED,
            "stt_engine": stt.name,
            "tts_engine": tts.name,
            "conversation_id": conversation_id,
            "speak_opening": bool(opening),
        })
        if opening:
            # The first turn is already in the transcript. Speak it as one short prompt.
            trace.event("speech_output.started", opening=True)
            sent = await _send_speech_chunk(websocket, tts, opening, 1, trace)
            await websocket.send_json({
                "type": "tts_stream_end", "total_chunks": int(sent), "audio_incomplete": not sent,
            })
            trace.event("speech_output.sent", chunks=int(sent), incomplete=not sent)
            wait_for_playback()
        else:
            trace.stage = "listening"
            trace.event("listening")

        while True:
            # Wait for the next WebSocket message — either raw binary (mic audio)
            # or a JSON text control message from the browser.
            try:
                # Drain provider events even when the browser stops sending audio.
                timeout = None
                if session is not None:
                    timeout = 0.1
                elif not paused and not tts_playing and not input_stalled:
                    # Even a silent microphone sends audio frames. Warn once per gap.
                    timeout = 15
                async with asyncio.timeout(timeout):
                    message = await websocket.receive()
            except TimeoutError:
                if session is None:
                    trace.event("microphone.no_data", level=logging.WARNING)
                    input_stalled = True
                    continue
                message = {}

            if message.get("type") == "websocket.disconnect":
                code = message.get("code")
                trace.event("socket.disconnected", code=code, stage=trace.stage,
                            level=logging.INFO if code in (1000, 1001) else logging.WARNING)
                break

            # ── JSON control messages sent by the browser ─────────────────────
            if "text" in message:
                try:
                    ctrl = json.loads(message["text"])
                except (TypeError, ValueError):
                    ctrl = None
                action = ctrl.get("type") if isinstance(ctrl, dict) else None
                if action in ("finish", "pause", "resume"):
                    trace.event("control." + action)
                if action == "finish":
                    # Flush speech without starting another AI turn. The browser lets
                    # the candidate correct the final words before sealing the transcript.
                    finishing = True
                    if session is None:
                        await websocket.send_json({
                            "type": "finish_ready", "text": " ".join(segments),
                        })
                        return
                    if finalize_at is None:
                        session.stop()
                        finalize_at = time.monotonic() + 10
                elif action == "pause" and finalize_at is None:
                    paused = True
                    if session is None and not tts_playing:
                        trace.stage = "paused"
                    if playback_timer:
                        playback_timer.cancel()
                    # Close the provider stream so a long pause cannot time out
                    # and submit the turn. Keep the finalized words for resume.
                    if session is None:
                        vad.reset()
                        await websocket.send_json({"type": "voice_paused"})
                    else:
                        session.stop()
                        finalize_at = time.monotonic() + 10
                elif action == "resume" and session is None:
                    paused = False
                    if not tts_playing:
                        trace.stage = "listening"
                    receiving_audio = input_stalled = False
                    if tts_playing and playback_timer and playback_timer.cancelled():
                        wait_for_playback()
                elif action == "tts_playback_done" and tts_playing:
                    tts_playing = False
                    if playback_timer:
                        playback_timer.cancel()
                        playback_timer = None
                    if ctrl.get("failed") is True:
                        trace.event("playback.failed", level=logging.WARNING, start=playback_start)
                    else:
                        trace.event("playback.completed", start=playback_start)
                    receiving_audio = input_stalled = False
                    trace.stage = "paused" if paused else "listening"
                    if not paused:
                        trace.event("listening")

            chunk = message.get("bytes")
            event = None
            if chunk and not paused and not tts_playing and finalize_at is None:
                if not receiving_audio or input_stalled:
                    trace.event("microphone.receiving")
                    receiving_audio = True
                    input_stalled = False
                event = vad.process_audio(chunk)
                if event == "speech_started" and session is None:
                    if not segments:
                        trace.turn += 1
                    trace.stage = "stt"
                    trace.event("stt.started", continuation=bool(segments))
                    speech_start = time.monotonic()
                    session = stt.new_session()
                    session.start()
                    await websocket.send_json({
                        "type": "vad", "event": "speech_started", "continuation": bool(segments),
                    })
                if session is not None:
                    session.feed(chunk)

            now = time.monotonic()
            if session is not None and finalize_at is None and (
                event == "speech_ended"
                or now - speech_start >= settings.max_answer_duration_seconds
            ):
                trace.event("speech.ended", start=speech_start,
                            reason="silence" if event == "speech_ended" else "limit")
                session.stop()
                finalize_at = now + 10
                await websocket.send_json({
                    "type": "vad", "event": "speech_ended",
                    "duration_s": round(now - speech_start, 2),
                })

            final_transcript = None
            if session is not None:
                done = False
                error = None
                error_type = "provider"
                preview = None
                for result in session.poll():
                    if result is None:
                        done = True
                        break
                    elif "error" in result:
                        error = result["error"]
                        error_type = result.get("error_type", "provider")
                        break
                    if text := result["text"].strip():
                        if result["is_final"]:
                            segments.append(text)
                            preview = " ".join(segments)
                        else:
                            preview = " ".join([*segments, text])

                # Publish only the latest draft, never a transient finalized prefix.
                if preview and not done and not error:
                    await websocket.send_json({"type": "interim", "text": preview})

                timed_out = (
                    not done and not error and finalize_at is not None and now >= finalize_at
                )
                if timed_out:
                    error = "Speech recognition timed out. Try speaking again."
                if done or error:
                    await session.aclose()
                    session = None
                    finalize_at = None
                    vad.reset()
                    final_transcript = " ".join(segments)
                    if error:
                        trace.event(
                            "stt.timeout" if timed_out else "stt.failed", level=logging.WARNING,
                            start=speech_start, error="TimeoutError" if timed_out else error_type,
                        )
                    elif not final_transcript and not paused:
                        trace.event("stt.empty", level=logging.WARNING, start=speech_start)
                    else:
                        trace.event("stt.completed", start=speech_start)
                    trace.stage = "paused" if paused else "listening"
                    if finishing:
                        await websocket.send_json({
                            "type": "finish_ready", "text": final_transcript,
                            "check_text": bool(error or not final_transcript),
                        })
                        return
                    if paused and not error:
                        if final_transcript:
                            await websocket.send_json({"type": "interim", "text": final_transcript})
                        await websocket.send_json({"type": "voice_paused"})
                        continue
                    segments.clear()
                    if error or not final_transcript:
                        await websocket.send_json({
                            "type": "turn_error",
                            "message": error or "No speech was recognized. Try speaking again.",
                        })
                        continue

            if final_transcript:
                trace.stage = "transcript_send"
                await websocket.send_json({
                    "type": "transcript", "text": final_transcript, "is_final": True,
                })
                with trace.step("context"):
                    history = await build_turn(
                        conversation, owner, final_transcript, SYSTEM_PROMPT,
                    )
                trace.stage = "model_request"
                await websocket.send_json({"type": "llm_start"})

                try:
                    with trace.step("model"):
                        model_start = time.monotonic()
                        tokens = []
                        async for token in llm.stream_chat(history):
                            if not tokens and token:
                                trace.event("model.first_token", start=model_start)
                            if token:
                                tokens.append(token)
                        response_text = "".join(tokens)
                except Exception as exc:
                    trace.stage = "listening"
                    status, message = model_error(exc)
                    await websocket.send_json({"type": "turn_error", "message": message})
                    if status == 401:
                        await websocket.close(code=1008)
                        return
                    vad.reset()
                    continue
                if not response_text.strip():
                    trace.event("model.empty", level=logging.WARNING)
                    trace.stage = "listening"
                    await websocket.send_json({
                        "type": "turn_error", "message": "The model returned an empty reply.",
                    })
                    vad.reset()
                    continue
                with trace.step("save"):
                    saved = await db.add_turn(
                        conversation_id, owner, final_transcript, response_text,
                    )
                if saved is None:
                    trace.event("save.rejected", level=logging.WARNING)
                    await websocket.send_json({
                        "type": "turn_error",
                        "message": "This conversation is no longer available.",
                    })
                    await websocket.close(code=1008)
                    return

                trace.stage = "reply_send"
                await websocket.send_json({"type": "turn_saved", "text": response_text})
                # ── Stage 4: Sequential TTS — one sentence at a time ────────
                # Split the full response into sentences, synthesize each one,
                # send text+audio pairs so the browser can show each sentence
                # as its audio plays.
                SENT_SPLIT = re.compile(r'(?<=[.!?])\s+')
                sentences = [s.strip() for s in SENT_SPLIT.split(response_text) if s.strip()]

                chunk_index = 0
                audio_incomplete = False
                tts_playing = True
                output_start = time.monotonic()
                trace.event("speech_output.started", sentences=len(sentences))
                for sentence in sentences:
                    text = _strip_markdown(sentence)
                    if not text:
                        continue
                    if not await _send_speech_chunk(websocket, tts, text, chunk_index + 1, trace):
                        audio_incomplete = True
                        break
                    chunk_index += 1

                await websocket.send_json({"type": "llm_done", "text": response_text})
                await websocket.send_json({
                    "type": "tts_stream_end",
                    "total_chunks": chunk_index,
                    **({"audio_incomplete": True, "text": response_text}
                       if audio_incomplete else {}),
                })

                trace.event(
                    "speech_output.sent", start=output_start, chunks=chunk_index,
                    incomplete=audio_incomplete,
                )
                wait_for_playback()

            # Periodic tick: send VAD state to browser ~every 0.5s for the
            # status indicator (speech_frames, silence_frames counters).
            tick_counter += 1
            if tick_counter % 16 == 0:
                await websocket.send_json({
                    "type": "tick",
                    "state": vad.state,
                    "speech_frames": vad._speech_frames,
                    "silence_frames": vad._silence_frames,
                    "silence_threshold": vad._silence_threshold,
                })

    except WebSocketDisconnect as exc:
        trace.event("socket.disconnected", code=exc.code, stage=trace.stage)
    except asyncio.CancelledError:
        trace.event("connection.cancelled", stage=trace.stage)
        raise
    except Exception as exc:
        if not trace.stage.endswith(".failed"):
            trace.failure("voice", exc, operation=trace.stage)
        # Keep provider exceptions and database details out of the browser.
        try:
            await websocket.send_json({
                "type": "error", "message": "Voice interrupted. Reconnect your microphone.",
            })
            await websocket.close(code=1011)
        except (WebSocketDisconnect, RuntimeError, OSError):
            trace.event("socket.unavailable", level=logging.WARNING)
    finally:
        if playback_timer:
            playback_timer.cancel()
        for resource in (session, llm, tts):
            if resource is not None:
                try:
                    await resource.aclose()
                except Exception as exc:
                    trace.failure("cleanup", exc, resource=type(resource).__name__)
        trace.event("connection.closed", stage=trace.stage)
