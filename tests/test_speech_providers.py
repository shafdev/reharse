import asyncio
import json
from base64 import b64encode
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from pydantic import SecretStr

from app.config import Settings
from app.providers.stt import elevenlabs as recognition
from app.providers.stt import gcp as google_recognition
from app.providers.tts import elevenlabs as synthesis
from app.providers.tts import gcp as google_synthesis
from app.providers.voice import VoiceConfigurationError, make_voice_providers


@pytest.mark.parametrize(
    ("stt_choice", "tts_choice"),
    [("gcp", "gcp"), ("elevenlabs", "gcp"), ("gcp", "elevenlabs"), ("elevenlabs", "elevenlabs")],
)
async def test_speech_providers_can_be_selected_independently(monkeypatch, stt_choice, tts_choice):
    monkeypatch.setattr(google_recognition.speech, "SpeechClient", object)
    monkeypatch.setattr(google_synthesis.texttospeech, "TextToSpeechClient", object)
    settings = Settings(
        _env_file=None, stt_provider=stt_choice, tts_provider=tts_choice,
        elevenlabs_api_key="test-key", elevenlabs_voice_id="test-voice",
    )
    stt, tts = make_voice_providers(settings)
    try:
        assert stt.name.startswith("ElevenLabs" if stt_choice == "elevenlabs" else "Google Cloud")
        assert tts.name.startswith("ElevenLabs" if tts_choice == "elevenlabs" else "Google Cloud")
    finally:
        await tts.aclose()


def test_google_groups_consecutive_interims_and_allows_revisions():
    speech = google_recognition.speech

    def part(text, final=False):
        return speech.StreamingRecognitionResult(
            alternatives=[speech.SpeechRecognitionAlternative(transcript=text)], is_final=final,
        )

    client = Mock()
    client.streaming_recognize.return_value = [
        speech.StreamingRecognizeResponse(results=results)
        for results in [
            [part("I deployed the app")],
            [part("I deployed the app"), part(" on GPS")],
            [part("I deployed"), part(" the app on GCP")],
            [part("I deployed the app", final=True), part(" on"), part(" GCP")],
            [part(" on GCP.", final=True)],
        ]
    ]
    session = google_recognition.StreamingSession(client, speech.StreamingRecognitionConfig())
    session._run()

    assert session.poll() == [
        {"text": "I deployed the app", "is_final": False},
        {"text": "I deployed the app on GPS", "is_final": False},
        {"text": "I deployed the app on GCP", "is_final": False},
        {"text": "I deployed the app", "is_final": True},
        {"text": "on GCP", "is_final": False},
        {"text": "on GCP.", "is_final": True},
        None,
    ]


def test_missing_elevenlabs_configuration_is_reported():
    settings = Settings(
        _env_file=None, stt_provider="elevenlabs", tts_provider="elevenlabs",
        elevenlabs_api_key="", elevenlabs_voice_id="",
    )
    with pytest.raises(VoiceConfigurationError, match="ELEVENLABS_API_KEY"):
        make_voice_providers(settings)
    settings = settings.model_copy(update={"elevenlabs_api_key": SecretStr("test-key")})
    with pytest.raises(VoiceConfigurationError, match="ELEVENLABS_VOICE_ID"):
        make_voice_providers(settings)


async def test_elevenlabs_stt_sends_pcm_and_waits_for_manual_commit(monkeypatch):
    class Socket:
        sent = []
        incoming = asyncio.Queue()
        closed = asyncio.Event()
        partial_read = asyncio.Event()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            self.closed.set()

        def __aiter__(self):
            return self

        async def __anext__(self):
            if self.sent and not self.sent[-1]["commit"] and self.incoming.empty():
                self.partial_read.set()
            return json.dumps(await self.incoming.get())

        async def send(self, message):
            body = json.loads(message)
            self.sent.append(body)
            if body["commit"]:
                self.incoming.put_nowait({"message_type": "committed_transcript", "text": "world"})
            else:
                self.incoming.put_nowait({"message_type": "partial_transcript", "text": "hello"})
                self.incoming.put_nowait({"message_type": "committed_transcript", "text": "hello"})

    socket = Socket()

    def open_socket(url, *, additional_headers, **kwargs):
        assert urlsplit(url).hostname == "api.elevenlabs.io"
        assert parse_qs(urlsplit(url).query) == {
            "model_id": ["scribe_v2_realtime"], "audio_format": ["pcm_16000"],
            "commit_strategy": ["manual"],
        }
        assert additional_headers == {"xi-api-key": "test-key"}
        return socket

    monkeypatch.setattr(recognition, "FixedEndpointConnection", open_socket)
    session = recognition.ElevenLabsSTTProvider("test-key", "scribe_v2_realtime").new_session()
    session.start()
    try:
        session.feed(b"\x01\x00")
        await asyncio.wait_for(socket.partial_read.wait(), timeout=1)
        assert session.poll() == [
            {"text": "hello", "is_final": False}, {"text": "hello", "is_final": True},
        ]
        assert not socket.closed.is_set()
        session.stop()
        session.stop()
        await asyncio.wait_for(socket.closed.wait(), timeout=1)
        assert session.poll() == [{"text": "world", "is_final": True}, None]
        assert socket.sent == [
            {
                "message_type": "input_audio_chunk", "sample_rate": 16000,
                "commit": False, "audio_base_64": b64encode(b"\x01\x00").decode(),
            },
            {
                "message_type": "input_audio_chunk", "sample_rate": 16000,
                "commit": True, "audio_base_64": "",
            },
        ]
    finally:
        await session.aclose()


async def test_elevenlabs_stt_handles_provider_errors_without_forwarding_details(monkeypatch):
    class ErrorSocket:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            closed.set()

        async def __aiter__(self):
            yield json.dumps({"message_type": "auth_error", "error": "private provider details"})

    closed = asyncio.Event()
    monkeypatch.setattr(
        recognition, "FixedEndpointConnection", lambda *args, **kwargs: ErrorSocket(),
    )
    session = recognition.ElevenLabsSTTProvider("test-key", "scribe_v2_realtime").new_session()
    session.start()
    try:
        await asyncio.wait_for(closed.wait(), timeout=1)
        assert session.poll() == [
            {"error": "ElevenLabs rejected the server’s speech recognition key."}, None,
        ]
    finally:
        await session.aclose()


async def test_elevenlabs_tts_returns_mp3_and_keeps_key_in_the_request(monkeypatch):
    requests = []

    def speech_api(request):
        requests.append(request)
        assert request.headers["xi-api-key"] == "test-key"
        assert request.headers["accept"] == "audio/mpeg"
        assert str(request.url) == (
            "https://api.elevenlabs.io/v1/text-to-speech/test-voice?output_format=mp3_44100_128"
        )
        assert json.loads(request.content) == {"text": "Hello!", "model_id": "eleven_flash_v2_5"}
        return httpx.Response(200, content=b"ID3mock", headers={"Content-Type": "audio/mpeg"})

    http_client = httpx.AsyncClient
    clients = []

    def open_client(**kwargs):
        client = http_client(transport=httpx.MockTransport(speech_api), **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(synthesis.httpx, "AsyncClient", open_client)
    provider = synthesis.ElevenLabsTTSProvider("test-key", "test-voice", "eleven_flash_v2_5")
    try:
        assert await provider.synthesize("  ") == b""
        assert await provider.synthesize("Hello!") == b"ID3mock"
        assert len(requests) == 1
    finally:
        await provider.aclose()
    assert clients[0].is_closed
