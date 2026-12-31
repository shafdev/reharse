CREATE TABLE IF NOT EXISTS conversations (
    id UUID PRIMARY KEY,
    user_id TEXT NOT NULL DEFAULT 'local',
    title TEXT NOT NULL DEFAULT 'New conversation',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    archived_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_conversations_user_updated
    ON conversations (user_id, archived_at, updated_at DESC);

CREATE TABLE IF NOT EXISTS messages (
    id BIGSERIAL PRIMARY KEY,
    conversation_id UUID NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    content TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (conversation_id, sequence)
);

CREATE INDEX IF NOT EXISTS idx_messages_conversation_sequence
    ON messages (conversation_id, sequence);

CREATE TABLE IF NOT EXISTS model_credentials (
    user_id TEXT PRIMARY KEY,
    credential_id UUID NOT NULL,
    base_url TEXT NOT NULL,
    encrypted_key BYTEA NOT NULL
);

ALTER TABLE conversations ADD COLUMN IF NOT EXISTS interview_type TEXT;


CREATE TABLE IF NOT EXISTS interview_materials (
    id UUID PRIMARY KEY,
    conversation_id UUID NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    size INTEGER NOT NULL CHECK (size BETWEEN 1 AND 10485760),
    status TEXT NOT NULL DEFAULT 'uploading' CHECK (status IN ('uploading','processing','ready','failed')),
    source BYTEA,
    extracted_text TEXT,
    error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK ((status = 'processing') = (source IS NOT NULL)),
    CHECK ((status = 'ready') = (extracted_text IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS idx_materials_interview ON interview_materials (conversation_id);
CREATE INDEX IF NOT EXISTS idx_materials_pending ON interview_materials (updated_at)
    WHERE status IN ('uploading', 'processing');

ALTER TABLE conversations ADD COLUMN IF NOT EXISTS finished_at TIMESTAMPTZ;
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS feedback JSONB;
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS feedback_started_at TIMESTAMPTZ;
