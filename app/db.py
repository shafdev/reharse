from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import asyncpg

from .config import get_settings
from .interviews import OPENING_QUESTIONS, InterviewType

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"

_pool: asyncpg.Pool | None = None


def _database_url() -> str:
    url = get_settings().database_url
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _row_to_dict(row: asyncpg.Record) -> dict[str, Any]:
    data = dict(row)
    for key, value in data.items():
        if isinstance(value, (datetime, UUID)):
            data[key] = str(value)
    return data


async def connect() -> None:
    global _pool
    if _pool is not None:
        return
    _pool = await asyncpg.create_pool(dsn=_database_url(), min_size=1, max_size=5)
    async with _pool.acquire() as conn:
        await conn.execute(SCHEMA_PATH.read_text(encoding="utf-8"))


async def disconnect() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


def pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("Database is not connected")
    return _pool


async def register_materials(conn, conversation_id: UUID, files: list[dict]) -> list[dict]:
    rows = []
    for file in files:
        file_id = uuid4()
        await conn.execute(
            """INSERT INTO interview_materials (id, conversation_id, name, size)
               VALUES ($1, $2, $3, $4)""",
            file_id, conversation_id, file["name"], file["size"],
        )
        rows.append({"id": str(file_id), "name": file["name"], "size": file["size"],
                     "status": "uploading", "error": None})
    return rows


async def create_conversation(
    user_id: str = "local",
    title: str = "New conversation",
    *,
    interview_type: InterviewType | None = None,
    materials: list[dict] | None = None,
) -> dict[str, Any]:
    conversation_id = uuid4()
    async with pool().acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """
                INSERT INTO conversations (id, user_id, title, interview_type)
                VALUES ($1, $2, $3, $4)
                RETURNING id, user_id, title, interview_type, created_at, updated_at, archived_at
                """,
                conversation_id, user_id, interview_type or title, interview_type,
            )
            conversation = _row_to_dict(row)
            if interview_type:
                opening = await conn.fetchrow(
                    """
                    INSERT INTO messages (conversation_id, role, content, sequence)
                    VALUES ($1, 'assistant', $2, 1)
                    RETURNING id, conversation_id, role, content, sequence, created_at
                    """,
                    conversation_id, OPENING_QUESTIONS[interview_type],
                )
                conversation["messages"] = [_row_to_dict(opening)]
                conversation["preview"] = opening["content"]
            if materials:
                conversation["materials"] = await register_materials(
                    conn, conversation_id, materials,
                )
            return conversation


async def list_conversations(user_id: str = "local") -> list[dict[str, Any]]:
    # Earlier Supabase conversations include a browser hash after the account ID.
    rows = await pool().fetch(
        """
        SELECT
            c.id,
            c.user_id,
            c.title,
            c.interview_type,
            c.finished_at,
            c.created_at,
            c.updated_at,
            c.archived_at,
            (
                SELECT m.content
                FROM messages m
                WHERE m.conversation_id = c.id
                ORDER BY m.sequence DESC
                LIMIT 1
            ) AS preview
        FROM conversations c
        WHERE
            (c.user_id = $1 OR starts_with(c.user_id, $1 || ':'))
            AND c.archived_at IS NULL
            AND EXISTS (
                SELECT 1
                FROM messages m
                WHERE m.conversation_id = c.id
            )
        ORDER BY c.created_at DESC, c.id DESC
        """,
        user_id,
    )
    return [_row_to_dict(row) for row in rows]


async def get_conversation(conversation_id: str, user_id: str = "local") -> dict[str, Any] | None:
    row = await pool().fetchrow(
        """
        SELECT id, user_id, title, interview_type, created_at, updated_at, archived_at,
               finished_at, feedback,
               COALESCE(feedback_started_at > NOW() - interval '2 minutes', false) AS reviewing
        FROM conversations
        WHERE id = $1 AND archived_at IS NULL
          AND (user_id = $2 OR starts_with(user_id, $2 || ':'))
        """,
        UUID(conversation_id),
        user_id,
    )
    if not row:
        return None
    conversation = _row_to_dict(row)
    if conversation["feedback"]:
        conversation["feedback"] = json.loads(conversation["feedback"])
    return conversation


async def update_conversation(
    conversation_id: str,
    *,
    user_id: str = "local",
    title: str | None = None,
    archived: bool | None = None,
) -> dict[str, Any] | None:
    row = await pool().fetchrow(
        """
        UPDATE conversations
        SET
            title = COALESCE($3, title),
            archived_at = CASE
                WHEN $4::boolean IS NULL THEN archived_at
                WHEN $4 THEN NOW()
                ELSE NULL
            END,
            updated_at = NOW()
        WHERE id = $1
          AND (user_id = $2 OR starts_with(user_id, $2 || ':'))
        RETURNING id, user_id, title, interview_type, finished_at, created_at,
                  updated_at, archived_at
        """,
        UUID(conversation_id),
        user_id,
        title,
        archived,
    )
    return _row_to_dict(row) if row else None


async def get_messages(conversation_id: str, *, user_id: str) -> list[dict[str, Any]]:
    rows = await pool().fetch(
        """
        SELECT m.id, m.conversation_id, m.role, m.content, m.sequence, m.created_at
        FROM messages AS m
        JOIN conversations AS c ON c.id = m.conversation_id
        WHERE c.id = $1 AND c.archived_at IS NULL
          AND (c.user_id = $2 OR starts_with(c.user_id, $2 || ':'))
        ORDER BY m.sequence ASC
        """,
        UUID(conversation_id),
        user_id,
    )
    return [_row_to_dict(row) for row in rows]


async def add_turn(
    conversation_id: str, user_id: str, user_text: str, assistant_text: str
) -> list[dict[str, Any]] | None:
    conversation_uuid = UUID(conversation_id)
    title = user_text.strip().splitlines()[0][:60]
    async with pool().acquire() as conn:
        async with conn.transaction():
            owned_conversation = await conn.fetchval(
                """
                SELECT id FROM conversations
                WHERE id = $1 AND archived_at IS NULL AND finished_at IS NULL
                  AND (user_id = $2 OR starts_with(user_id, $2 || ':'))
                FOR UPDATE
                """,
                conversation_uuid,
                user_id,
            )
            if owned_conversation is None:
                return None
            sequence = await conn.fetchval(
                "SELECT COALESCE(MAX(sequence), 0) + 1 FROM messages WHERE conversation_id = $1",
                conversation_uuid,
            )
            rows = await conn.fetch(
                """
                WITH saved AS (
                    INSERT INTO messages (conversation_id, role, content, sequence)
                    VALUES ($1, 'user', $2, $4), ($1, 'assistant', $3, $4 + 1)
                    RETURNING id, conversation_id, role, content, sequence, created_at
                )
                SELECT * FROM saved ORDER BY sequence
                """,
                conversation_uuid,
                user_text,
                assistant_text,
                sequence,
            )
            await conn.execute(
                """
                UPDATE conversations
                SET title = CASE WHEN title = 'New conversation' THEN $2 ELSE title END,
                    updated_at = NOW()
                WHERE id = $1
                """,
                conversation_uuid,
                title,
            )
    return [_row_to_dict(row) for row in rows]


async def get_model_credential(owner: str) -> dict[str, Any] | None:
    row = await pool().fetchrow(
        "SELECT credential_id, base_url, encrypted_key FROM model_credentials WHERE user_id = $1",
        owner,
    )
    return _row_to_dict(row) if row else None


async def save_model_credential(owner: str, base_url: str, encrypted_key: bytes) -> str:
    # A new ID prevents stale tabs from silently using a replacement key.
    credential_id = uuid4()
    await pool().execute(
        """
        INSERT INTO model_credentials (user_id, credential_id, base_url, encrypted_key)
        VALUES ($1, $2, $3, $4)
        ON CONFLICT (user_id) DO UPDATE SET
            credential_id = EXCLUDED.credential_id,
            base_url = EXCLUDED.base_url,
            encrypted_key = EXCLUDED.encrypted_key
        """,
        owner, credential_id, base_url, encrypted_key,
    )
    return str(credential_id)


async def delete_model_credential(owner: str) -> None:
    await pool().execute("DELETE FROM model_credentials WHERE user_id = $1", owner)


async def finish_interview(cid: UUID, owner: str, answer: str) -> bool:
    """Serialize against incoming turns and make repeat submissions idempotent."""
    async with pool().acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            """SELECT finished_at FROM conversations
               WHERE id = $1 AND archived_at IS NULL AND interview_type IS NOT NULL
                 AND (user_id = $2 OR starts_with(user_id, $2 || ':')) FOR UPDATE""",
            cid, owner,
        )
        if not row:
            return False
        if row["finished_at"] is not None:
            return True
        if answer:
            await conn.execute(
                """INSERT INTO messages (conversation_id, role, content, sequence)
                   SELECT $1, 'user', $2, COALESCE(MAX(sequence), 0) + 1
                   FROM messages WHERE conversation_id = $1""",
                cid, answer,
            )
        await conn.execute(
            "UPDATE conversations SET finished_at = NOW(), updated_at = NOW() WHERE id = $1", cid,
        )
    return True


async def claim_review(cid: UUID, owner: str) -> datetime | None:
    # A timestamp is both a lease and a token. A stale worker cannot replace a later report.
    return await pool().fetchval(
        """UPDATE conversations SET feedback_started_at = clock_timestamp()
           WHERE id = $1 AND archived_at IS NULL AND finished_at IS NOT NULL
             AND (user_id = $2 OR starts_with(user_id, $2 || ':'))
             AND feedback IS NULL AND (feedback_started_at IS NULL
                 OR feedback_started_at <= NOW() - interval '2 minutes')
           RETURNING feedback_started_at""",
        cid, owner,
    )


async def complete_review(cid: UUID, owner: str, started: datetime, report: dict | None) -> bool:
    return bool(await pool().fetchval(
        """UPDATE conversations SET feedback = $4::jsonb, feedback_started_at = NULL
           WHERE id = $1 AND feedback_started_at = $3 AND archived_at IS NULL
             AND (user_id = $2 OR starts_with(user_id, $2 || ':'))
           RETURNING id""",
        cid, owner, started, json.dumps(report) if report is not None else None,
    ))
