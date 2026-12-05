from urllib.parse import quote

import httpx

from .base import TTSProvider

TTS_URL = "https://api.elevenlabs.io/v1/text-to-speech"


class ElevenLabsTTSProvider(TTSProvider):
    name = "ElevenLabs Text-to-Speech"

    def __init__(self, api_key: str, voice_id: str, model: str):
        self._voice_id = voice_id
        self._model = model
        self._client = httpx.AsyncClient(
            headers={"xi-api-key": api_key, "Accept": "audio/mpeg"}, timeout=20,
            follow_redirects=False,
        )

    async def synthesize(self, text: str, voice: str | None = None) -> bytes:
        if not text.strip():
            return b""
        voice_id = quote(voice or self._voice_id, safe="")
        response = await self._client.post(
            f"{TTS_URL}/{voice_id}",
            params={"output_format": "mp3_44100_128"},
            json={"text": text, "model_id": self._model},
        )
        response.raise_for_status()
        return response.content

    async def aclose(self) -> None:
        await self._client.aclose()
