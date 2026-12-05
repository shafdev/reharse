import asyncio
import json
import logging
import re
import time

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect

from .. import db
from ..config import get_settings
from ..providers.llm.openai import OpenAILLMProvider, model_error
from ..providers.stt.base import STTSession
from ..providers.vad.detector import VoiceActivityDetector
from ..providers.voice import VoiceConfigurationError, make_voice_providers
from .browser_session import parse_model_key, resolve_model_endpoint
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


# The browser sends its key and endpoint first, then waits for config before sending PCM.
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
    key = None
    base_url = None
    access_token = None
    if isinstance(credentials, dict) and credentials.get("type") == "model_key":
        key = parse_model_key(credentials.get("key"))
        base_url = credentials.get("base_url")
        access_token = credentials.get("access_token")
    del credentials
    try:
        owner = account_owner(await verify_account(websocket, access_token))
    except HTTPException as exc:
        event = "sign_in_required" if exc.status_code == 401 else "error"
        await websocket.send_json({"type": event, "message": exc.detail})
        await websocket.close(code=1008)
        return
    del access_token
    if key is None:
        await websocket.send_json({"type": "error", "message": "Enter your model API key."})
        await websocket.close(code=1008)
        return

    try:
        endpoint, model = resolve_model_endpoint(base_url)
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
        vad = VoiceActivityDetector()
        stt, tts = make_voice_providers(settings)
        llm = OpenAILLMProvider(api_key=key, base_url=endpoint, model=model)
    except VoiceConfigurationError as exc:
        await websocket.send_json({"type": "error", "message": str(exc)})
        await websocket.close(code=1011)
        return
    except Exception as exc:
        if tts is not None:
            await tts.aclose()
        logger.error("Voice setup failed (%s)", type(exc).__name__)
        await websocket.send_json({
            "type": "error",
            "message": "Voice is unavailable. Try text chat or reconnect the microphone.",
        })
        await websocket.close(code=1011)
        return
    del key

    session: STTSession | None = None
    segments: list[str] = []
    speech_start = 0.0
    finalize_at: float | None = None
    tick_counter = 0

    # When True the browser is playing TTS audio.
    # We discard incoming mic chunks during this window so the speaker output
    # does NOT re-trigger the VAD (echo / feedback loop prevention).
    tts_playing = False

    try:
        await websocket.send_json({
            "type": "config",
            "silence_threshold_frames": vad._silence_threshold,
            "silence_timeout_s": round(vad._silence_threshold * vad.FRAME_DURATION_S, 2),
            "speech_threshold_frames": vad.SPEECH_FRAMES_REQUIRED,
            "stt_engine": stt.name,
            "tts_engine": tts.name,
            "conversation_id": conversation_id,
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
            # The only control message we expect is "tts_playback_done", which
            # the browser sends after it has finished playing all TTS audio chunks.
            # We use this as the signal to un-mute VAD so the user can speak again.
            if "text" in message:
                try:
                    ctrl = json.loads(message["text"])
                except (TypeError, ValueError):
                    ctrl = None
                if isinstance(ctrl, dict) and ctrl.get("type") == "tts_playback_done":
                    tts_playing = False
                    logger.info("Voice playback done, re-enabling VAD")

            chunk = message.get("bytes")
            event = None
            if chunk and not tts_playing and finalize_at is None:
                event = vad.process_audio(chunk)
                if event == "speech_started" and session is None:
                    speech_start = time.monotonic()
                    session = stt.new_session()
                    session.start()
                    segments.clear()
                    await websocket.send_json({"type": "vad", "event": "speech_started"})
                if session is not None:
                    session.feed(chunk)

            now = time.monotonic()
            if session is not None and finalize_at is None and (
                event == "speech_ended" or now - speech_start >= settings.max_answer_duration_seconds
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
                for result in session.poll():
                    if result is None:
                        done = True
                        break
                    elif "error" in result:
                        error = result["error"]
                        break
                    elif result["is_final"]:
                        if text := result["text"].strip():
                            segments.append(text)
                            await websocket.send_json({
                                "type": "interim", "text": " ".join(segments),
                            })
                    elif text := result["text"].strip():
                        await websocket.send_json({
                            "type": "interim", "text": " ".join([*segments, text]),
                        })

                if not done and finalize_at is not None and now >= finalize_at:
                    error = error or "Speech recognition timed out. Try speaking again."
                if done or error:
                    await session.aclose()
                    session = None
                    finalize_at = None
                    vad.reset()
                    final_transcript = " ".join(segments)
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
                stored_messages = await db.get_messages(conversation_id, user_id=owner)
                history = [{"role": "system", "content": SYSTEM_PROMPT}]
                history.extend(
                    {"role": message["role"], "content": message["content"]}
                    for message in stored_messages
                    if message["role"] in {"user", "assistant"}
                )
                history.append({"role": "user", "content": final_transcript})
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
                        "type": "turn_error", "message": "This conversation is no longer available.",
                    })
                    await websocket.close(code=1008)
                    return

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
                    try:
                        mp3 = await tts.synthesize(text)
                    except Exception as exc:
                        logger.warning("Speech synthesis failed (%s)", type(exc).__name__)
                        audio_incomplete = True
                        break
                    if not mp3:
                        audio_incomplete = True
                        break
                    chunk_index += 1
                    await websocket.send_json({
                        "type": "tts_chunk_start",
                        "index": chunk_index,
                        "text": text,
                        "bytes": len(mp3),
                    })
                    await websocket.send_bytes(mp3)

                await websocket.send_json({"type": "llm_done", "text": response_text})
                await websocket.send_json({
                    "type": "tts_stream_end",
                    "total_chunks": chunk_index,
                    **({"audio_incomplete": True, "text": response_text} if audio_incomplete else {}),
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
