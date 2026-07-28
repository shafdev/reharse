# Voice Interview Coach Architecture

This diagram reflects the project as currently implemented in this checkout.

```mermaid
flowchart LR
    User["User"]

    subgraph Browser["Browser frontend"]
        ChatUI["frontend/index.html<br/>conversation history, messages, voice dock"]
        TestUI["test_components/stt_test.html<br/>legacy voice test page"]
        Mic["MediaDevices microphone"]
        Worklet["audio-worklet.js<br/>Float32 audio to PCM16"]
        Player["AudioContext playback<br/>queued MP3 chunks"]
    end

    subgraph FastAPI["FastAPI backend"]
        Health["GET /health"]
        ConvAPI["/api/conversations<br/>list, create, load, update"]
        ChatAPI["POST /api/conversations/{id}/messages<br/>typed chat"]
        VoiceWS["/ws/conversations/{id}/voice<br/>/ws/vad_gcp_tts"]
        DBLayer["app/db.py<br/>asyncpg pool + SQL helpers"]
    end

    subgraph Database["PostgreSQL"]
        Schema["db/schema.sql"]
        Conversations["conversations"]
        Messages["messages"]
    end

    subgraph Providers["Provider layer"]
        VAD["VoiceActivityDetector<br/>Silero VAD"]
        STT["GCPSTTProvider<br/>streaming STT"]
        LLM["OpenAILLMProvider<br/>stream_chat"]
        TTS["GCPTTSProvider<br/>sentence-level MP3 synthesis"]
    end

    subgraph External["External services"]
        Silero["Silero VAD model"]
        GoogleSTT["Google Cloud Speech-to-Text"]
        OpenAI["OpenAI Chat Completions API"]
        DeepSeek["DeepSeek provider exists"]
        GoogleTTS["Google Cloud Text-to-Speech"]
    end

    subgraph Config["Configuration"]
        Env[".env / environment"]
        Settings["app/config.py"]
    end

    User --> ChatUI
    User --> Mic
    ChatUI -- "REST JSON" --> ConvAPI
    ChatUI -- "typed message" --> ChatAPI
    ChatUI -- "voice session" --> VoiceWS
    TestUI -- "legacy voice session" --> VoiceWS
    Mic --> Worklet
    Worklet -- "binary PCM frames" --> VoiceWS
    VoiceWS -- "events + MP3 bytes" --> ChatUI
    VoiceWS -- "binary MP3 chunks" --> Player
    Player --> User

    ConvAPI --> DBLayer
    ChatAPI --> DBLayer
    VoiceWS --> DBLayer
    DBLayer --> Schema
    DBLayer --> Conversations
    DBLayer --> Messages

    VoiceWS --> VAD
    VAD -. "loads" .-> Silero
    VoiceWS --> STT
    STT --> GoogleSTT
    ChatAPI --> LLM
    VoiceWS --> LLM
    LLM --> OpenAI
    LLM -. "alternate provider" .-> DeepSeek
    VoiceWS --> TTS
    TTS --> GoogleTTS

    Env --> Settings
    Settings --> DBLayer
    Settings --> VAD
    Settings --> STT
    Settings --> LLM
    Settings --> TTS
    Health --> Settings
```

## Runtime Flow

1. The frontend lists conversations from `GET /api/conversations`.
2. Selecting a conversation loads stored messages from PostgreSQL.
3. Typed chat posts to `POST /api/conversations/{id}/messages`, stores the user turn, sends stored context to the LLM, then stores the assistant response.
4. Voice chat connects to `/ws/conversations/{id}/voice`, loads stored messages into the LLM context, and sends microphone PCM frames over the WebSocket.
5. The backend uses Silero VAD to detect speech boundaries and Google Cloud streaming STT to produce interim and final transcripts.
6. Final user transcripts and assistant responses are persisted to PostgreSQL via asyncpg.
7. Assistant responses are split into speakable sentence chunks, synthesized by Google Cloud TTS, and streamed back as MP3 bytes.
8. The browser queues MP3 playback and sends `tts_playback_done` when audio finishes so the backend can listen again.

## Notes

- Persistence is intentionally simple: `FastAPI -> asyncpg -> PostgreSQL`.
- There is no SQLAlchemy or Alembic layer. The checked-in schema lives in `db/schema.sql` and is applied at app startup.
- Raw audio and MP3 output are not stored. Only conversation text is persisted.
- The older `/ws/vad_gcp_tts` URL still works; it creates a new conversation automatically for compatibility.
