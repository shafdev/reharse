from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import asyncpg

from .config import get_settings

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


async def create_conversation(user_id: str = "local", title: str = "New conversation") -> dict[str, Any]:
    conversation_id = uuid4()
    row = await pool().fetchrow(
        """
        INSERT INTO conversations (id, user_id, title)
        VALUES ($1, $2, $3)
        RETURNING id, user_id, title, created_at, updated_at, archived_at
        """,
        conversation_id,
        user_id,
        title,
    )
    return _row_to_dict(row)


async def list_conversations(user_id: str = "local") -> list[dict[str, Any]]:
    rows = await pool().fetch(
        """
        SELECT
            c.id,
            c.user_id,
            c.title,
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
            c.user_id = $1
            AND c.archived_at IS NULL
            AND EXISTS (
                SELECT 1
                FROM messages m
                WHERE m.conversation_id = c.id
            )
        ORDER BY c.updated_at DESC
        """,
        user_id,
    )
    return [_row_to_dict(row) for row in rows]


async def get_conversation(conversation_id: str, user_id: str = "local") -> dict[str, Any] | None:
    row = await pool().fetchrow(
        """
        SELECT id, user_id, title, created_at, updated_at, archived_at
        FROM conversations
        WHERE id = $1 AND user_id = $2 AND archived_at IS NULL
        """,
        UUID(conversation_id),
        user_id,
    )
    return _row_to_dict(row) if row else None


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
        WHERE id = $1 AND user_id = $2
        RETURNING id, user_id, title, created_at, updated_at, archived_at
        """,
        UUID(conversation_id),
        user_id,
        title,
        archived,
    )
    return _row_to_dict(row) if row else None


async def get_messages(conversation_id: str) -> list[dict[str, Any]]:
    rows = await pool().fetch(
        """
        SELECT id, conversation_id, role, content, sequence, created_at
        FROM messages
        WHERE conversation_id = $1
        ORDER BY sequence ASC
        """,
        UUID(conversation_id),
    )
    return [_row_to_dict(row) for row in rows]


async def add_message(conversation_id: str, role: str, content: str) -> dict[str, Any]:
    async with pool().acquire() as conn:
        async with conn.transaction():
            sequence = await conn.fetchval(
                "SELECT COALESCE(MAX(sequence), 0) + 1 FROM messages WHERE conversation_id = $1",
                UUID(conversation_id),
            )
            row = await conn.fetchrow(
                """
                INSERT INTO messages (conversation_id, role, content, sequence)
                VALUES ($1, $2, $3, $4)
                RETURNING id, conversation_id, role, content, sequence, created_at
                """,
                UUID(conversation_id),
                role,
                content,
                sequence,
            )
            await conn.execute(
                "UPDATE conversations SET updated_at = NOW() WHERE id = $1",
                UUID(conversation_id),
            )
    return _row_to_dict(row)


async def maybe_set_generated_title(conversation_id: str, user_text: str) -> None:
    title = user_text.strip().splitlines()[0][:60] or "New conversation"
    await pool().execute(
        """
        UPDATE conversations
        SET title = $2, updated_at = NOW()
        WHERE id = $1 AND title = 'New conversation'
        """,
        UUID(conversation_id),
        title,
    )
