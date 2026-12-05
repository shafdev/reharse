# backend/app/providers/tts/gcp.py
import asyncio
import logging

from google.cloud import texttospeech

from ...config import get_settings
from .base import TTSProvider

logger = logging.getLogger(__name__)


class GCPTTSProvider(TTSProvider):
    """
    Text-to-Speech provider using Google Cloud TTS API.

    This adapter is stateless. It takes a string of text and returns MP3 bytes.
    The gRPC network call is run in a thread pool so it doesn't block the
    asyncio event loop of the FastAPI server.
    """

    name = "Google Cloud Text-to-Speech"

    def __init__(self):
        self.settings = get_settings()

        # Initialize the GCP client (automatically uses ADC credentials)
        self.client = texttospeech.TextToSpeechClient()

        # Extract the default voice and language from config (e.g., 'en-US-Neural2-D')
        self.voice_name = self.settings.tts_voice
        self.language_code = "-".join(self.voice_name.split("-")[:2])  # extracts "en-US"

        # Pre-build the default config objects for performance
        self._default_voice = texttospeech.VoiceSelectionParams(
            language_code=self.language_code,
            name=self.voice_name,
        )

        # We output MP3 because it's highly compressed and directly supported by Web Audio API
        self._audio_config = texttospeech.AudioConfig(
            audio_encoding=texttospeech.AudioEncoding.MP3
        )

    async def synthesize(self, text: str, voice: str | None = None) -> bytes:
        """
        Convert text to MP3 audio bytes asynchronously.
        """
        if not text or not text.strip():
            return b""

        synthesis_input = texttospeech.SynthesisInput(text=text)

        # Allow overriding the default voice
        voice_params = self._default_voice
        if voice:
            lang_code = "-".join(voice.split("-")[:2])
            voice_params = texttospeech.VoiceSelectionParams(
                language_code=lang_code,
                name=voice,
            )

        # This inner function performs the blocking network call
        def sync_call() -> bytes:
            try:
                response = self.client.synthesize_speech(
                    input=synthesis_input,
                    voice=voice_params,
                    audio_config=self._audio_config,
                )
                return response.audio_content
            except Exception as e:
                logger.error(f"GCP TTS error: {e}")
                return b""

        # Run the blocking call in the default executor (thread pool)
        loop = asyncio.get_running_loop()
        audio_bytes = await loop.run_in_executor(None, sync_call)

        return audio_bytes
