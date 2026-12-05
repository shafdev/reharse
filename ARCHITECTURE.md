# Voice Interview Coach Architecture

This diagram reflects the project as currently implemented in this checkout.

```mermaid
flowchart LR
    User["User"]

    subgraph Browser["Browser frontend"]
        ChatUI["frontend/index.html<br/>conversation history, messages, voice dock"]
        BrowserKey["Settings<br/>model endpoint and API key held in tab memory"]
        Mic["MediaDevices microphone"]
        Worklet["audio-worklet.js<br/>Float32 audio to PCM16"]
        Player["AudioContext playback<br/>queued MP3 chunks"]
    end

    subgraph FastAPI["FastAPI backend"]
        Health["GET /health"]
        Session["GET /api/session<br/>verified Supabase account"]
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
        STT["Streaming STT adapter"]
        LLM["OpenAILLMProvider<br/>stream_chat"]
        TTS["TTS adapter<br/>sentence-level MP3 synthesis"]
    end

    subgraph External["External services"]
        Supabase["Supabase Auth<br/>pre-created reviewer accounts"]
        Silero["Silero VAD model"]
        GoogleSTT["Google Cloud Speech-to-Text"]
        OpenAI["OpenAI-compatible Chat Completions endpoint"]
        GoogleTTS["Google Cloud Text-to-Speech"]
        ElevenLabs["ElevenLabs<br/>Realtime STT and MP3 TTS"]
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
    ChatUI --> Session
    ChatUI -- "email and password" --> Supabase
    Session -- "verify access token" --> Supabase
    BrowserKey -- "Key and endpoint headers" --> ChatAPI
    BrowserKey -- "first WebSocket message" --> VoiceWS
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
    STT --> ElevenLabs
    ChatAPI --> LLM
    VoiceWS --> LLM
    LLM --> OpenAI
    VoiceWS --> TTS
    TTS --> GoogleTTS
    TTS --> ElevenLabs

    Env --> Settings
    Settings --> DBLayer
    Settings --> VAD
    Settings --> STT
    Settings --> LLM
    Settings --> TTS
    Health --> Settings
```

## Runtime Flow

1. FastAPI serves the frontend. The browser signs in with Supabase. FastAPI verifies the access token and uses the account ID to scope conversation reads and writes.
2. Selecting a conversation loads stored messages from PostgreSQL.
3. Typed chat sends the selected endpoint, key, and message to `POST /api/conversations/{id}/messages`. FastAPI validates the endpoint, adds the saved context, requests a reply, and saves the completed turn.
4. Voice chat connects to `/ws/conversations/{id}/voice`, sends the endpoint and key from Settings, then sends microphone PCM frames over the WebSocket.
5. Silero VAD detects speech boundaries. The selected streaming STT adapter produces interim and final transcript segments.
6. Each voice turn loads the latest shared history and saves its final transcript and assistant response together.
7. The selected TTS adapter synthesizes sentences into MP3 chunks for browser playback.
8. The browser queues MP3 playback and sends `tts_playback_done` when audio finishes so the backend can listen again.

## Notes

- Persistence is intentionally simple: `FastAPI -> asyncpg -> PostgreSQL`.
- There is no SQLAlchemy or Alembic layer. The checked-in schema lives in `db/schema.sql` and is applied at app startup.
- Raw audio and MP3 output are not stored. Only conversation text is persisted.
- The older `/ws/vad_gcp_tts` URL still creates a conversation for the authenticated browser session.
