"""Interview-scoped document registration, upload and status."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from . import db
from .api.supabase_auth import require_account_owner

MAX_FILES = 5
MAX_BYTES = 10 * 1024 * 1024
router = APIRouter(prefix="/api/conversations/{conversation_id}/materials", tags=["materials"])
Owner = Annotated[str, Depends(require_account_owner)]


class Material(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    size: int = Field(strict=True, gt=0, le=MAX_BYTES)

    @field_validator("name")
    @classmethod
    def check_name(cls, name: str) -> str:
        if not name.isprintable() or "/" in name or "\\" in name:
            raise ValueError("Invalid filename")
        if not name.lower().endswith((".pdf", ".docx", ".txt", ".md", ".markdown")):
            raise ValueError("Unsupported file type")
        return name


class MaterialChanges(BaseModel):
    add: list[Material] = Field(default_factory=list, max_length=MAX_FILES)
    remove: list[UUID] = Field(default_factory=list, max_length=MAX_FILES)


async def list_files(conversation_id: UUID, owner: str, *, context: bool = False) -> list[dict]:
    # One statement snapshots all documents. Never return the source bytes to the browser.
    rows = await db.pool().fetch(
        """
        SELECT m.id, m.name, m.size, m.status, m.error,
               CASE WHEN $3 THEN m.extracted_text END AS body
        FROM interview_materials m JOIN conversations c ON c.id = m.conversation_id
        WHERE c.id = $1 AND c.archived_at IS NULL
          AND (c.user_id = $2 OR starts_with(c.user_id, $2 || ':'))
        ORDER BY m.created_at, m.id
        """, conversation_id, owner, context,
    )
    if context:
        return [dict(row) for row in rows]
    return [{key: row[key] for key in ("id", "name", "size", "status", "error")} for row in rows]


@router.get("")
async def status(conversation_id: UUID, owner: Owner) -> list[dict]:
    if not await db.get_conversation(str(conversation_id), user_id=owner):
        raise HTTPException(404, "Interview not found")
    return await list_files(conversation_id, owner)


@router.patch("")
async def edit(conversation_id: UUID, changes: MaterialChanges, owner: Owner) -> dict:
    async with db.pool().acquire() as conn, conn.transaction():
        found = await conn.fetchval(
            """SELECT id FROM conversations WHERE id = $1 AND archived_at IS NULL
               AND finished_at IS NULL
               AND (user_id = $2 OR starts_with(user_id, $2 || ':')) FOR UPDATE""",
            conversation_id, owner,
        )
        if not found:
            raise HTTPException(404, "Interview not found")
        await conn.execute(
            "DELETE FROM interview_materials WHERE conversation_id = $1 AND id = ANY($2::uuid[])",
            conversation_id, changes.remove,
        )
        count = await conn.fetchval(
            "SELECT count(*) FROM interview_materials WHERE conversation_id = $1", conversation_id,
        )
        if count + len(changes.add) > MAX_FILES:
            raise HTTPException(409, "Keep up to five files. Reopen the materials to refresh.")
        added = await db.register_materials(
            conn, conversation_id, [f.model_dump() for f in changes.add],
        )
    return {"added": added, "materials": await list_files(conversation_id, owner)}


@router.put("/{file_id}")
async def upload(conversation_id: UUID, file_id: UUID, request: Request, owner: Owner) -> dict:
    row = await db.pool().fetchrow(
        """SELECT m.size, m.status FROM interview_materials m JOIN conversations c
           ON c.id = m.conversation_id WHERE c.id = $1 AND m.id = $2
           AND c.archived_at IS NULL AND c.finished_at IS NULL
           AND (c.user_id = $3 OR starts_with(c.user_id, $3 || ':'))""",
        conversation_id, file_id, owner,
    )
    if not row:
        raise HTTPException(404, "File not found")
    if row["status"] not in ("uploading", "failed"):
        raise HTTPException(409, "File already uploaded.")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > row["size"]:
            raise HTTPException(413, "File is larger than expected. Remove it and add it again.")
        data.extend(chunk)
    if len(data) != row["size"]:
        raise HTTPException(400, "Upload incomplete. Retry this file.")
    saved = await db.pool().fetchval(
        """UPDATE interview_materials m SET status = 'processing', source = $4, error = NULL,
                  updated_at = now()
           FROM conversations c WHERE m.conversation_id = c.id AND c.id = $1 AND m.id = $2
             AND c.archived_at IS NULL AND c.finished_at IS NULL
             AND (c.user_id = $3 OR starts_with(c.user_id, $3 || ':'))
             AND m.status IN ('uploading', 'failed') RETURNING m.id""",
        conversation_id, file_id, owner, bytes(data),
    )
    if not saved:
        raise HTTPException(409, "File was removed or already uploaded.")
    request.app.state.materials_wakeup.set()
    return {"status": "processing"}
