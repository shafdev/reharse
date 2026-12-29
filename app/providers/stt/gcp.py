# backend/app/providers/stt/gcp.py
"""
GCP Speech-to-Text provider.

Two modes:
  1. Batch (GCPSTTProvider.transcribe)     — single API call after speech ends.
  2. Streaming (GCPSTTProvider.new_session) — real-time interim + final results
     while the user is speaking, using GCP streaming_recognize in a background thread.
"""
import asyncio
import logging
import queue
import threading

from google.cloud import speech

from ...config import get_settings
from .base import RecognitionEvent, STTProvider

logger = logging.getLogger(__name__)


class GCPSTTProvider(STTProvider):
    """
    Batch Speech-to-Text using Google Cloud Speech-to-Text v1 recognize API.

    Usage:
        stt = GCPSTTProvider()
        text = await stt.transcribe(audio_bytes, domain="swe")
    """

    name = "Google Cloud Speech-to-Text"

    def __init__(self):
        self.settings = get_settings()
        self.client = speech.SpeechClient()
        logger.info("GCP STT client initialized")

    def _get_config(self, domain: str) -> speech.RecognitionConfig:
        """Build recognition config with domain-specific phrase hints."""
        phrases = {
            "swe": ["Kubernetes", "API", "SQL", "Kafka", "Redis", "microservices", "REST", "GraphQL"],
            "ml": ["PyTorch", "TensorFlow", "gradient descent", "transformers", "backpropagation"],
            "data": ["ETL", "Spark", "Flink", "window functions", "data warehouse"],
        }.get(domain, [])

        return speech.RecognitionConfig(
            encoding=speech.RecognitionConfig.AudioEncoding.LINEAR16,
            sample_rate_hertz=16000,
            language_code="en-US",
            enable_automatic_punctuation=True,
            model="latest_long",
            use_enhanced=True,
            speech_contexts=[speech.SpeechContext(phrases=phrases)] if phrases else [],
        )

    async def transcribe(self, audio_data: bytes, domain: str = "swe") -> str:
        """
        Transcribe a complete audio buffer in one batch API call.

        Args:
            audio_data: Raw PCM bytes (16kHz, 16-bit, mono).
            domain: Interview domain for phrase hints.

        Returns:
            The full transcript as a string, or "" if nothing recognized.
        """
        if not audio_data:
            return ""

        config = self._get_config(domain)
        audio = speech.RecognitionAudio(content=audio_data)

        logger.info(f"STT batch request: {len(audio_data)} bytes")

        def _sync_call() -> str:
            try:
                response = self.client.recognize(config=config, audio=audio)
                parts = []
                for result in response.results:
                    if result.alternatives:
                        parts.append(result.alternatives[0].transcript)
                transcript = " ".join(parts)
                logger.info(f"STT result: '{transcript[:80]}'")
                return transcript
            except Exception as e:
                logger.error(f"GCP STT error: {e}", exc_info=True)
                return ""

        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, _sync_call)

    def new_session(self, domain: str = "swe") -> "StreamingSession":
        """Create a new streaming STT session for one utterance."""
        return StreamingSession(self.client, self._get_streaming_config(domain))

    def _get_streaming_config(self, domain: str) -> speech.StreamingRecognitionConfig:
        phrases = {
            "swe": ["Kubernetes", "API", "SQL", "Kafka", "Redis", "microservices", "REST", "GraphQL"],
            "ml": ["PyTorch", "TensorFlow", "gradient descent", "transformers", "backpropagation"],
            "data": ["ETL", "Spark", "Flink", "window functions", "data warehouse"],
        }.get(domain, [])
        return speech.StreamingRecognitionConfig(
            config=speech.RecognitionConfig(
                encoding=speech.RecognitionConfig.AudioEncoding.LINEAR16,
                sample_rate_hertz=16000,
                language_code="en-US",
                enable_automatic_punctuation=True,
                model="latest_long",
                use_enhanced=True,
                speech_contexts=[speech.SpeechContext(phrases=phrases)] if phrases else [],
            ),
            interim_results=True,  # send partial results as the user speaks
        )


class StreamingSession:
    """
    One GCP streaming_recognize session — covers a single speech utterance.

    Usage:
        session = stt.new_session()
        session.start()
        session.feed(chunk)          # call for every audio chunk
        for result in session.poll():  # call after each feed
            ...                      # result: {"text": ..., "is_final": bool}
                                     # or      {"error": ...}
                                     # or      None  (session finished)
        session.stop()               # send sentinel to GCP — waits for final results
    """

    def __init__(self, client: speech.SpeechClient, config: speech.StreamingRecognitionConfig):
        self._client  = client
        self._config  = config
        self._audio_q: queue.Queue = queue.Queue()   # bytes → GCP thread
        self._result_q: queue.Queue = queue.Queue()  # results ← GCP thread
        self._thread  = threading.Thread(target=self._run, daemon=True)
        self._stopped = False

    def start(self) -> None:
        """Start the background thread that opens the GCP streaming session."""
        self._thread.start()
        logger.info("STT streaming session started")

    def feed(self, chunk: bytes) -> None:
        """Push one audio chunk into the GCP stream."""
        if not self._stopped:
            self._audio_q.put(chunk)

    def stop(self) -> None:
        """Signal end-of-audio to GCP. The session will drain and finish."""
        if not self._stopped:
            self._stopped = True
            self._audio_q.put(None)
            logger.info("STT streaming session stopped — draining")

    async def aclose(self) -> None:
        self.stop()

    def poll(self) -> list[RecognitionEvent]:
        """
        Non-blocking drain of the result queue.
        Returns a list that may contain:
          {"text": "...", "is_final": bool}  — interim or final transcript
          {"error": "..."}                   — GCP error
          None                               — session fully finished
        """
        results = []
        while True:
            try:
                results.append(self._result_q.get_nowait())
            except queue.Empty:
                break
        return results

    def _run(self) -> None:
        """Runs in a background thread. Feeds audio to GCP, puts results on result_q."""
        def requests():
            # Yield audio chunks until the None sentinel arrives
            while True:
                chunk = self._audio_q.get()
                if chunk is None:
                    return
                yield speech.StreamingRecognizeRequest(audio_content=chunk)

        try:
            for response in self._client.streaming_recognize(
                self._config, requests(), timeout=get_settings().max_answer_duration_seconds + 20,
            ):
                # Google splits a single draft into consecutive parts by stability.
                # The next response revises that draft, so only join within this response.
                interim_parts = []
                for result in response.results:
                    if not result.alternatives:
                        continue
                    text = result.alternatives[0].transcript.strip()
                    if not text:
                        continue
                    if result.is_final:
                        self._result_q.put({"text": text, "is_final": True})
                    else:
                        interim_parts.append(text)
                if interim_parts:
                    self._result_q.put({"text": " ".join(interim_parts), "is_final": False})
        except Exception as e:
            logger.warning("Google speech recognition failed (%s)", type(e).__name__)
            self._result_q.put({"error": "Google speech recognition failed. Try speaking again."})
        finally:
            self._result_q.put(None)  # signal that the session is done
            logger.info("STT streaming session finished")
