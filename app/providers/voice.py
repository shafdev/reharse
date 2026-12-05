from ..config import Settings
from .stt.base import StreamingSTTProvider
from .tts.base import TTSProvider


class VoiceConfigurationError(ValueError):
    """An enabled voice provider has incomplete configuration."""


def make_voice_providers(settings: Settings) -> tuple[StreamingSTTProvider, TTSProvider]:
    key = settings.elevenlabs_api_key.get_secret_value().strip()
    voice = settings.elevenlabs_voice_id.strip()
    if "elevenlabs" in (settings.stt_provider, settings.tts_provider) and not key:
        raise VoiceConfigurationError("Set ELEVENLABS_API_KEY to enable ElevenLabs voice.")
    if settings.tts_provider == "elevenlabs" and not voice:
        raise VoiceConfigurationError("Set ELEVENLABS_VOICE_ID to enable ElevenLabs speech output.")

    stt: StreamingSTTProvider
    tts: TTSProvider
    if settings.stt_provider == "elevenlabs":
        from .stt.elevenlabs import ElevenLabsSTTProvider

        stt = ElevenLabsSTTProvider(key, settings.elevenlabs_stt_model)
    else:
        from .stt.gcp import GCPSTTProvider

        stt = GCPSTTProvider()

    if settings.tts_provider == "elevenlabs":
        from .tts.elevenlabs import ElevenLabsTTSProvider

        tts = ElevenLabsTTSProvider(key, voice, settings.elevenlabs_tts_model)
    else:
        from .tts.gcp import GCPTTSProvider

        tts = GCPTTSProvider()
    return stt, tts
