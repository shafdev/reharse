# cd /my_projects/tutorials/voice_ai/voice_interview_v1
# source  /home/shfk2/my_projects/tutorials/voice_ai/voice_interview_coach/backend/.venv/bin/activate
# uvicorn app.main:app --reload --port 8000

#cd /my_projects/tutorials/voice_ai/voice_interview_v1/test_components
# python3 -m http.server 8080

# Step 9: Full pipeline — VAD + GCP streaming STT + LLM + TTS

import asyncio
import json
import logging
import re
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from .. import db
from ..providers.vad.detector import VoiceActivityDetector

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


# ─────────────────────────────────────────────────────────────────────────────
# STEP 9: /ws/vad_gcp_tts
#
# Full pipeline with GCP streaming STT (replaces Whisper batch):
#   VAD → GCP streaming STT (live interim) → LLM (streaming) → GCP TTS (sentence chunks)
#
# Differences from Step 8:
#   - STT is streaming: GCP gets audio in real-time while user speaks,
#     returns interim transcripts live, then a final transcript on silence.
#   - No hangover buffering needed — GCP session is stopped on speech_ended
#     and keeps returning results until it emits the final transcript.
#   - LLM+TTS concurrent pipeline is identical to Step 8.
#
# Message flow:
#   Browser → <binary PCM>
#   Browser → {"type": "tts_playback_done"}
#   Server  → {"type": "config", ...}
#   Server  → {"type": "vad",        "event": "speech_started"}
#   Server  → {"type": "interim",    "text": "..."}   ← updates live while speaking
#   Server  → {"type": "vad",        "event": "speech_ended", "duration_s": N}
#   Server  → {"type": "transcript", "text": "...", "is_final": true}
#   Server  → {"type": "llm_start"}
#   Server  → {"type": "llm_token",  "token": "..."}
#   Server  → {"type": "llm_done",   "text": "..."}
#   Server  → {"type": "tts_chunk_start", "index": N, "text": "...", "bytes": N}
#   Server  → <binary MP3>
#   Server  → {"type": "tts_stream_end", "total_chunks": N}
# ─────────────────────────────────────────────────────────────────────────────
@test_router.websocket("/ws/vad_gcp_tts")
@test_router.websocket("/ws/conversations/{conversation_id}/voice")
async def vad_gcp_tts_test(websocket: WebSocket, conversation_id: str | None = None):
    from ..providers.stt.gcp import GCPSTTProvider
    from ..providers.llm.openai import OpenAILLMProvider
    from ..providers.tts.gcp import GCPTTSProvider

    await websocket.accept()
    logger.info("[VAD-GCP-TTS] Client connected")

    try:
        if conversation_id is None:
            conversation = await db.create_conversation()
            conversation_id = conversation["id"]
        else:
            conversation = await db.get_conversation(conversation_id)
            if conversation is None:
                await websocket.send_json({
                    "type": "error",
                    "message": "Conversation not found",
                })
                await websocket.close(code=1008)
                return
        stored_messages = await db.get_messages(conversation_id)
    except Exception as e:
        logger.error(f"[VAD-GCP-TTS] Conversation setup error: {e}")
        await websocket.send_json({"type": "error", "message": str(e)})
        await websocket.close(code=1011)
        return

    # One instance of each provider per connection.
    # They are stateless (except history below), so safe to reuse across turns.
    vad = VoiceActivityDetector()
    stt = GCPSTTProvider()
    llm = OpenAILLMProvider()
    tts = GCPTTSProvider()

    session = None   # GCP StreamingSession — created on speech_started,
                          # stopped on speech_ended, set back to None when drained
    speech_start = 0.0
    tick_counter = 0

    # Multi-turn conversation history: grows with each [user, assistant] pair.
    # Passed to the LLM on every call so it has context of previous turns.
    # System prompt is prepended once and stays for the entire session.
    history: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]
    history.extend(
        {"role": message["role"], "content": message["content"]}
        for message in stored_messages
        if message["role"] in {"user", "assistant"}
    )

    # When True the browser is playing TTS audio.
    # We discard incoming mic chunks during this window so the speaker output
    # does NOT re-trigger the VAD (echo / feedback loop prevention).
    tts_playing = False

    # Tell the browser the VAD thresholds and which engines are active
    await websocket.send_json({
        "type": "config",
        "silence_threshold_frames": vad._silence_threshold,
        "silence_timeout_s": round(vad._silence_threshold * vad.FRAME_DURATION_S, 2),
        "speech_threshold_frames": vad.SPEECH_FRAMES_REQUIRED,
        "stt_engine": "GCP Streaming STT",
        "tts_engine": "GCP Neural2",
        "conversation_id": conversation_id,
    })

    try:
        while True:
            # Wait for the next WebSocket message — either raw binary (mic audio)
            # or a JSON text control message from the browser.
            message = await websocket.receive()

            if message.get("type") == "websocket.disconnect":
                break

            # ── JSON control messages sent by the browser ─────────────────────
            # The only control message we expect is "tts_playback_done", which
            # the browser sends after it has finished playing all TTS audio chunks.
            # We use this as the signal to un-mute VAD so the user can speak again.
            if "text" in message:
                try:
                    ctrl = json.loads(message["text"])
                except Exception:
                    continue
                if ctrl.get("type") == "tts_playback_done":
                    tts_playing = False
                    logger.info("[VAD-GCP-TTS] TTS playback done, re-enabling VAD")
                continue

            if "bytes" not in message:
                continue

            chunk = message["bytes"]

            # ── Echo gate: skip processing while TTS is playing ───────────────
            # Without this, the microphone picks up the speaker output,
            # the VAD fires, and we'd transcribe and respond to our own TTS.
            if tts_playing:
                continue

            # ── STAGE 1: VAD — detect speech start / end ─────────────────────
            # process_audio() buffers the chunk internally, fires on frame boundaries.
            # Returns "speech_started", "speech_ended", or None.
            event = vad.process_audio(chunk)

            if event == "speech_started":
                speech_start = time.time()
                # Open a fresh GCP streaming session for this utterance.
                # GCP runs recognition in a background thread; we feed audio
                # via session.feed() and read results via session.poll().
                session = stt.new_session()
                session.start()
                session.feed(chunk)  # include the chunk that triggered speech_started
                logger.info("[VAD-GCP-TTS] speech_started — streaming to GCP")
                await websocket.send_json({"type": "vad", "event": "speech_started"})

            elif session is not None:
                # We're in SPEECH state — keep sending audio to GCP in real-time.
                # GCP produces interim transcripts as it receives audio.
                session.feed(chunk)

            if event == "speech_ended" and session is not None:
                duration_s = round(time.time() - speech_start, 2)
                # Signal EOF to GCP. It will process any remaining buffered audio,
                # emit a final transcript, and close the recognition stream.
                session.stop()
                logger.info(f"[VAD-GCP-TTS] speech_ended {duration_s}s — waiting for GCP final")
                await websocket.send_json({"type": "vad", "event": "speech_ended", "duration_s": duration_s})

            # ── STAGE 2: Poll GCP streaming results ──────────────────────────
            # session.poll() is non-blocking — it drains whatever results the
            # background GCP thread has produced since the last call.
            # Results can be:
            #   None         → session fully drained (no more results coming)
            #   is_final=False → partial/interim transcript (user still speaking)
            #   is_final=True  → final confirmed transcript (after session.stop())
            final_transcript = None
            if session is not None:
                for result in session.poll():
                    if result is None:
                        # GCP thread finished — clear session so a new one starts
                        # on the next utterance
                        session = None
                        break
                    elif "error" in result:
                        logger.error(f"[VAD-GCP-TTS] GCP error: {result['error']}")
                        await websocket.send_json({"type": "error", "message": result["error"]})
                    elif result["is_final"]:
                        # Confirmed transcript — store and proceed to LLM+TTS.
                        # GCP can return is_final BEFORE our VAD fires speech_ended
                        # (e.g. on a natural sentence boundary mid-stream).
                        # If that happens, session.stop() hasn't been called yet,
                        # so the background thread's requests() generator is still
                        # blocking on _audio_q.get() — with no more audio coming,
                        # GCP will eventually raise an "Audio Timeout Error".
                        # Calling stop() here puts the None sentinel in _audio_q,
                        # which terminates the generator and closes the GCP stream
                        # cleanly regardless of whether speech_ended already fired.
                        # Calling stop() twice is harmless — extra None values in
                        # the queue are never consumed once requests() has returned.
                        session.stop()
                        final_transcript = result["text"]
                        logger.info(f"[VAD-GCP-TTS] final: '{final_transcript}'")
                        await websocket.send_json({
                            "type": "transcript",
                            "text": final_transcript,
                            "is_final": True,
                        })
                        session = None  # utterance complete, reset for next turn
                        break
                    else:
                        # Interim result — show live in the browser while user speaks,
                        # but don't act on it yet (wait for is_final).
                        await websocket.send_json({"type": "interim", "text": result["text"]})

            # ── STAGES 3 + 4: concurrent LLM streaming + sentence-level TTS ──
            # We only enter this block once per utterance — when GCP has given
            # us the confirmed final transcript.
            if final_transcript:
                history.append({"role": "user", "content": final_transcript})
                await db.add_message(conversation_id, "user", final_transcript)
                await db.maybe_set_generated_title(conversation_id, final_transcript)
                await websocket.send_json({"type": "llm_start"})

                # ── Stage 3: LLM streaming (accumulate only) ──────────────────
                full_response: list[str] = []
                try:
                    async for token in llm.stream_chat(history):
                        full_response.append(token)
                except Exception as e:
                    logger.error(f"[VAD-GCP-TTS] LLM error: {e}")
                    await websocket.send_json({"type": "error", "message": str(e)})

                response_text = "".join(full_response)
                history.append({"role": "assistant", "content": response_text})
                if response_text.strip():
                    await db.add_message(conversation_id, "assistant", response_text)
                logger.info(f"[VAD-GCP-TTS] LLM done: '{response_text[:80]}'")

                # ── Stage 4: Sequential TTS — one sentence at a time ────────
                # Split the full response into sentences, synthesize each one,
                # send text+audio pairs so the browser can show each sentence
                # as its audio plays.
                SENT_SPLIT = re.compile(r'(?<=[.!?])\s+')
                sentences = [s.strip() for s in SENT_SPLIT.split(response_text) if s.strip()]

                chunk_index = 0
                tts_playing = True
                for i, sentence in enumerate(sentences):
                    text = _strip_markdown(sentence)
                    if not text:
                        continue
                    try:
                        mp3 = await tts.synthesize(text)
                        if mp3:
                            chunk_index += 1
                            await websocket.send_json({
                                "type": "tts_chunk_start",
                                "index": chunk_index,
                                "text": text,
                                "bytes": len(mp3),
                            })
                            await websocket.send_bytes(mp3)
                            logger.info(
                                "[VAD-GCP-TTS] chunk %d/%d: '%s' (%dB)",
                                chunk_index, len(sentences), text[:50], len(mp3),
                            )
                    except Exception as e:
                        logger.error(f"[VAD-GCP-TTS] TTS error: {e}")
                        await websocket.send_json({"type": "error", "message": str(e)})

                vad.reset()
                logger.info("[VAD-GCP-TTS] VAD reset for next turn")

                await websocket.send_json({"type": "llm_done", "text": response_text})
                await websocket.send_json({
                    "type": "tts_stream_end",
                    "total_chunks": chunk_index,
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

    except (WebSocketDisconnect, RuntimeError):
        # Clean up the GCP thread if the browser disconnects mid-utterance
        if session:
            session.stop()
    finally:
        logger.info("[VAD-GCP-TTS] Client disconnected")
