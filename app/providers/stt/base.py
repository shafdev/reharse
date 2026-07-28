# backend/app/providers/stt/base.py
#
# Abstract base class for Speech-to-Text providers.
# The simplified interface uses batch transcription (one call per utterance).

from abc import ABC, abstractmethod


class STTProvider(ABC):
    """Abstract interface for Speech-to-Text providers.

    Usage:
        text = await provider.transcribe(audio_bytes, domain="swe")
    """

    @abstractmethod
    async def transcribe(self, audio_data: bytes, domain: str = "swe") -> str:
        """Transcribe a complete audio buffer.

        Args:
            audio_data: Raw PCM bytes (16kHz, 16-bit mono).
            domain: Interview domain for phrase hints.

        Returns:
            The transcript as a string, or "" if nothing recognized.
        """
