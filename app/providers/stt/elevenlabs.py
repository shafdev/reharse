import asyncio
import json
import logging
from base64 import b64encode
from urllib.parse import urlencode

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import WebSocketException

from .base import RecognitionEvent

logger = logging.getLogger(__name__)
REALTIME_URL = "wss://api.elevenlabs.io/v1/speech-to-text/realtime"
RECOGNITION_FAILED = "ElevenLabs speech recognition failed. Try speaking again."
ERROR_MESSAGES = {
    "auth_error": "ElevenLabs rejected the server’s speech recognition key.",
    "quota_exceeded": "ElevenLabs speech recognition quota has been reached.",
    "rate_limited": "ElevenLabs speech recognition is rate limited. Try again shortly.",
    "unaccepted_terms": "Accept the Scribe terms in the ElevenLabs dashboard.",
}


class FixedEndpointConnection(connect):
    def process_redirect(self, exc: Exception) -> Exception:
        # The API key is valid only for the configured ElevenLabs host.
        return exc


class ElevenLabsSTTProvider:
    name = "ElevenLabs Speech-to-Text"

    def __init__(self, api_key: str, model: str):
        self._api_key = api_key
        self._model = model

    def new_session(self, domain: str = "swe") -> "ElevenLabsSTTSession":
        return ElevenLabsSTTSession(self._api_key, self._model)


class ElevenLabsSTTSession:
    def __init__(self, api_key: str, model: str):
        query = urlencode({
            "model_id": model,
            "audio_format": "pcm_16000",
            "commit_strategy": "manual",
        })
        self._url = f"{REALTIME_URL}?{query}"
        self._api_key = api_key
        self._audio: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=128)
        self._events: list[RecognitionEvent] = []
        self._worker: asyncio.Task[None] | None = None
        self._stopped = False
        self._commit_sent = False

    def start(self) -> None:
        self._worker = asyncio.create_task(self._run())

    def feed(self, chunk: bytes) -> None:
        if not self._stopped:
            self._enqueue(chunk)

    def stop(self) -> None:
        if not self._stopped:
            self._stopped = True
            self._enqueue(None)

    def poll(self) -> list[RecognitionEvent]:
        events, self._events = self._events, []
        return events

    async def aclose(self) -> None:
        self._stopped = True
        if self._worker is not None:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)

    def _enqueue(self, chunk: bytes | None) -> None:
        try:
            self._audio.put_nowait(chunk)
        except asyncio.QueueFull:
            self._events.append({"error": RECOGNITION_FAILED})
            self._stopped = True
            if self._worker is not None:
                self._worker.cancel()

    async def _send_audio(self, socket: ClientConnection) -> None:
        while True:
            chunk = await self._audio.get()
            commit = chunk is None
            if commit:
                self._commit_sent = True
            await socket.send(json.dumps({
                "message_type": "input_audio_chunk",
                "audio_base_64": b64encode(chunk or b"").decode("ascii"),
                "sample_rate": 16000,
                "commit": commit,
            }))
            if commit:
                return

    async def _read_transcripts(self, socket: ClientConnection) -> None:
        async for message in socket:
            event = json.loads(message)
            kind = event.get("message_type")
            if kind in {"partial_transcript", "committed_transcript"}:
                final = kind == "committed_transcript"
                self._events.append({"text": event["text"], "is_final": final})
                if final and self._commit_sent:
                    return
            elif kind in ERROR_MESSAGES or "error" in event or kind == "error":
                self._events.append({"error": ERROR_MESSAGES.get(kind, RECOGNITION_FAILED)})
                return
        self._events.append({"error": RECOGNITION_FAILED})

    async def _run(self) -> None:
        try:
            async with FixedEndpointConnection(
                self._url, additional_headers={"xi-api-key": self._api_key},
                open_timeout=5, close_timeout=1,
            ) as socket:
                sender = asyncio.create_task(self._send_audio(socket))
                reader = asyncio.create_task(self._read_transcripts(socket))
                try:
                    done, _ = await asyncio.wait(
                        {sender, reader}, return_when=asyncio.FIRST_COMPLETED,
                    )
                    if sender in done:
                        await sender
                    await reader
                finally:
                    sender.cancel()
                    reader.cancel()
                    await asyncio.gather(sender, reader, return_exceptions=True)
        except (WebSocketException, OSError, ValueError, KeyError, AttributeError) as exc:
            logger.warning("ElevenLabs speech recognition failed (%s)", type(exc).__name__)
            self._events.append({"error": RECOGNITION_FAILED})
        finally:
            self._events.append(None)
