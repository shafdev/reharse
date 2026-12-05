# backend/app/providers/tts/base.py
#
# Abstract base class for all Text-to-Speech providers.
# Concrete implementation: GCPTTSProvider (Component 05).

from abc import ABC, abstractmethod


class TTSProvider(ABC):
    """Abstract interface for all Text-to-Speech providers.

    Usage:
        audio_bytes = await tts.synthesize("Hello, let's begin the interview.")
        await websocket.send_bytes(audio_bytes)

    The returned bytes are MP3-encoded audio suitable for:
        - Direct WebSocket binary send to the browser
        - Browser-side decoding via AudioContext.decodeAudioData()
    """

    name: str

    async def aclose(self) -> None:
        """Release any resources owned by the adapter."""

    @abstractmethod
    async def synthesize(self, text: str, voice: str | None = None) -> bytes:
        """Convert text to audio bytes.

        Args:
            text: The text to speak.
                  Keep under ~500 chars for low latency (questions, feedback).
                  Longer text is fine for session summaries.
            voice: Optional voice name override (provider-specific format).
                   Uses the provider's configured default if None.

        Returns:
            Audio data as bytes. Format: MP3.
            Returns b"" (empty bytes) if text is empty or whitespace-only.
        """
