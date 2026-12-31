import asyncio
import json
import logging
import re
import time
import traceback

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect

from .. import db
from ..config import get_settings
from ..providers.llm.openai import OpenAILLMProvider, model_error
from ..providers.stt.base import STTSession
from ..providers.tts.base import TTSProvider
from ..providers.vad.detector import VoiceActivityDetector
from ..providers.voice import VoiceConfigurationError, make_voice_providers
from ..turns import build_turn
from .browser_session import resolve_model_credentials
from .supabase_auth import account_owner, can_send_credentials, verify_account

logger = logging.getLogger(__name__)

test_router = APIRouter()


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


async def _send_speech_chunk(websocket: WebSocket, tts: TTSProvider, text: str, index: int) -> bool:
    try:
        audio = await tts.synthesize(text)
    except Exception as exc:
        logger.warning("Speech synthesis failed (%s)", type(exc).__name__)
        return False
    if not audio:
        return False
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
    scheme = "https" if websocket.url.scheme == "wss" else "http"
    expected_origin = f"{scheme}://{websocket.url.netloc}"
    if (
        not can_send_credentials(websocket)
        or websocket.headers.get("origin") != expected_origin
    ):
        await websocket.close(code=1008)
        return

    await websocket.accept()
    try:
        credentials = await asyncio.wait_for(websocket.receive_json(), timeout=10)
    except WebSocketDisconnect:
        return
    except (TimeoutError, KeyError, ValueError):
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
        owner = account_owner(await verify_account(websocket, access_token))
    except HTTPException as exc:
        event = "sign_in_required" if exc.status_code == 401 else "error"
        await websocket.send_json({"type": event, "message": exc.detail})
        await websocket.close(code=1008)
        return
    del access_token
    try:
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
    try:
        if conversation_id is None:
            conversation = await db.create_conversation(user_id=owner)
            conversation_id = conversation["id"]
        else:
            conversation = await db.get_conversation(conversation_id, user_id=owner)
            if conversation is None:
                await websocket.send_json({
                    "type": "error",
                    "message": "Conversation not found",
                })
                await websocket.close(code=1008)
                return
        if conversation and conversation.get("finished_at"):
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
        await websocket.send_json({"type": "error", "message": str(exc)})
        await websocket.close(code=1011)
        return
    except Exception as exc:
        failure = traceback.extract_tb(exc.__traceback__)[-1]
        attribute = exc.name if isinstance(exc, AttributeError) else None
        logger.error(
            "Voice setup failed (%s) at %s:%d in %s; missing attribute: %s",
            type(exc).__name__,
            failure.filename,
            failure.lineno,
            failure.name,
            attribute if attribute and attribute.isidentifier() else "unavailable",
        )
        if tts is not None:
            await tts.aclose()
        await websocket.send_json({
            "type": "error",
            "message": "Voice is unavailable. Try text chat or reconnect the microphone.",
        })
        await websocket.close(code=1011)
        return
    del key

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
            sent = await _send_speech_chunk(websocket, tts, opening, 1)
            await websocket.send_json({
                "type": "tts_stream_end", "total_chunks": int(sent), "audio_incomplete": not sent,
            })

        while True:
            # Wait for the next WebSocket message — either raw binary (mic audio)
            # or a JSON text control message from the browser.
            try:
                # Drain provider events even when the browser stops sending audio.
                async with asyncio.timeout(0.1 if session is not None else None):
                    message = await websocket.receive()
            except TimeoutError:
                message = {}

            if message.get("type") == "websocket.disconnect":
                break

            # ── JSON control messages sent by the browser ─────────────────────
            if "text" in message:
                try:
                    ctrl = json.loads(message["text"])
                except (TypeError, ValueError):
                    ctrl = None
                action = ctrl.get("type") if isinstance(ctrl, dict) else None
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
                elif action == "tts_playback_done":
                    tts_playing = False
                    logger.info("Voice playback done, re-enabling VAD")

            chunk = message.get("bytes")
            event = None
            if chunk and not paused and not tts_playing and finalize_at is None:
                event = vad.process_audio(chunk)
                if event == "speech_started" and session is None:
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
                preview = None
                for result in session.poll():
                    if result is None:
                        done = True
                        break
                    elif "error" in result:
                        error = result["error"]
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

                if not done and finalize_at is not None and now >= finalize_at:
                    error = error or "Speech recognition timed out. Try speaking again."
                if done or error:
                    await session.aclose()
                    session = None
                    finalize_at = None
                    vad.reset()
                    final_transcript = " ".join(segments)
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
                await websocket.send_json({
                    "type": "transcript", "text": final_transcript, "is_final": True,
                })
                history = await build_turn(conversation, owner, final_transcript, SYSTEM_PROMPT)
                await websocket.send_json({"type": "llm_start"})

                try:
                    response_text = "".join([token async for token in llm.stream_chat(history)])
                except Exception as exc:
                    logger.warning("Voice model request failed (%s)", type(exc).__name__)
                    status, message = model_error(exc)
                    await websocket.send_json({"type": "turn_error", "message": message})
                    if status == 401:
                        await websocket.close(code=1008)
                        return
                    vad.reset()
                    continue
                if not response_text.strip():
                    await websocket.send_json({
                        "type": "turn_error", "message": "The model returned an empty reply.",
                    })
                    vad.reset()
                    continue
                saved = await db.add_turn(conversation_id, owner, final_transcript, response_text)
                if saved is None:
                    await websocket.send_json({
                        "type": "turn_error",
                        "message": "This conversation is no longer available.",
                    })
                    await websocket.close(code=1008)
                    return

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
                for sentence in sentences:
                    text = _strip_markdown(sentence)
                    if not text:
                        continue
                    if not await _send_speech_chunk(websocket, tts, text, chunk_index + 1):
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

    except WebSocketDisconnect:
        pass
    finally:
        try:
            if session:
                await session.aclose()
        finally:
            try:
                await llm.aclose()
            finally:
                await tts.aclose()
        logger.info("Voice client disconnected")
