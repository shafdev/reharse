# backend/app/config.py
#
# Central settings class. All configuration comes from environment variables
# or the .env file in the backend/ directory.
# Loaded once at startup and cached via lru_cache.

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",           # looks for .env in the CWD (run uvicorn from backend/)
        env_file_encoding="utf-8",
        extra="ignore",            # silently ignore extra env vars
    )

    # ── App ───────────────────────────────────────────────────────────────────
    app_env: str = "development"
    log_level: str = "INFO"

    # ── GCP ───────────────────────────────────────────────────────────────────
    gcp_project_id: str = ""
    google_application_credentials: str = ""

    # ── LLM — OpenAI ──────────────────────────────────────────────────────────
    openai_api_key: str = ""
    openai_model: str = "gpt-4o"

    # ── LLM — DeepSeek (uses same openai SDK, different base_url) ─────────────
    deepseek_api_key: str = ""
    deepseek_model: str = "deepseek-chat"
    deepseek_base_url: str = "https://api.deepseek.com"

    # Which LLM provider to use. Accepted values: "openai" | "deepseek"
    llm_provider: str = "openai"

    # ── Cross-session memory ──────────────────────────────────────────────────
    summary_model: str = "gpt-4o-mini"   # cheaper model for conversation summaries
    memory_window_size: int = 20         # max raw messages before summarization

    # ── RAG / Document embeddings ─────────────────────────────────────────────
    embedding_model: str = "text-embedding-3-small"
    rag_top_k: int = 3                     # chunks to retrieve per query
    rag_chunk_size: int = 1000             # chars per chunk
    rag_chunk_overlap: int = 200           # overlap between chunks

    # ── Database ───────────────────────────────────────────────────────────────
    database_url: str = "postgresql://interview:interview@localhost:5432/interview_coach"

    # ── Redis ──────────────────────────────────────────────────────────────────
    redis_url: str = "redis://localhost:6379/0"

    # ── Interview defaults ─────────────────────────────────────────────────────
    default_question_count: int = 5
    silence_timeout_seconds: float = 1.5
    max_answer_duration_seconds: float = 120.0
    # webrtcvad scale: 0 (least aggressive) → 3 (most aggressive / noise-resistant)
    vad_aggressiveness: int = 3

    # ── TTS ────────────────────────────────────────────────────────────────────
    tts_voice: str = "en-US-Chirp3-HD-Aoede"


@lru_cache
def get_settings() -> Settings:
    """Return the cached Settings instance. Call this everywhere instead of Settings()."""
    return Settings()
