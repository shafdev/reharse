# backend/app/providers/stt/base.py
#
# Abstract base class for Speech-to-Text providers.
# The simplified interface uses batch transcription (one call per utterance).

from abc import ABC, abstractmethod
from typing import NotRequired, Protocol, TypedDict


class Transcript(TypedDict):
    text: str
    is_final: bool


class RecognitionError(TypedDict):
    error: str
    error_type: NotRequired[str]


# A final transcript covers a segment. None means the whole stream is drained.
RecognitionEvent = Transcript | RecognitionError | None


class STTSession(Protocol):
    def start(self) -> None: ...
    def feed(self, chunk: bytes) -> None: ...
    def stop(self) -> None: ...
    def poll(self) -> list[RecognitionEvent]: ...
    async def aclose(self) -> None: ...


class StreamingSTTProvider(Protocol):
    name: str

    def new_session(self, domain: str = "swe") -> STTSession: ...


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
