"""A single PostgreSQL-backed queue consumer, started with the API."""
import asyncio
import json
import logging
import os
import sys
from pathlib import Path

from . import db
from .extract_document import MAX_TEXT_BYTES

logger = logging.getLogger(__name__)
EXTRACTOR = Path(__file__).with_name("extract_document.py")


async def extract(name: str, data: bytes) -> dict:
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-I", str(EXTRACTOR), name.rsplit(".", 1)[-1].lower(),
        env={"PATH": os.defpath}, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(data), timeout=25)
        if process.returncode == 0:
            return json.loads(output)
    except (TimeoutError, ValueError, BrokenPipeError, ConnectionResetError):
        pass
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    return {"error": "This file took too many resources to read. Try a shorter excerpt."}


async def process_next() -> bool:
    # Only one parser across Uvicorn workers. Releasing the connection on shutdown
    # releases the lock and leaves the queued bytes available for another attempt.
    async with db.pool().acquire() as conn:
        if not await conn.fetchval("SELECT pg_try_advisory_lock(8372435661)"):
            return False
        try:
            row = await conn.fetchrow(
                """SELECT id, conversation_id, name, source FROM interview_materials
                   WHERE status = 'processing' ORDER BY updated_at, id LIMIT 1"""
            )
            if not row:
                return False
            result = await extract(row["name"], row["source"])
            async with conn.transaction():
                # Serialize with edits/removals and check the combined budget atomically.
                await conn.execute("SELECT id FROM conversations WHERE id = $1 FOR UPDATE",
                                   row["conversation_id"])
                used = await conn.fetchval(
                    """SELECT COALESCE(sum(octet_length(extracted_text)), 0)
                       FROM interview_materials WHERE conversation_id = $1""",
                    row["conversation_id"],
                )
                text = result.get("text")
                error = result.get("error")
                if text and used + len(text.encode()) > MAX_TEXT_BYTES:
                    text = None
                    error = "Combined text limit reached. Remove a file or try a shorter excerpt."
                await conn.execute(
                    """UPDATE interview_materials SET source = NULL, extracted_text = $2,
                              error = $3, status = $4, updated_at = now()
                       WHERE id = $1 AND status = 'processing'""",
                    row["id"], text, error, "ready" if text else "failed",
                )
            return True
        finally:
            await conn.execute("SELECT pg_advisory_unlock(8372435661)")


async def run(wakeup: asyncio.Event) -> None:
    while True:
        wakeup.clear()
        try:
            await db.pool().execute(
                """UPDATE interview_materials SET status = 'failed',
                          error = 'Upload interrupted. Choose the file again.'
                   WHERE status = 'uploading' AND updated_at < now() - interval '5 minutes'"""
            )
            while await process_next():
                pass
        except Exception as exc:
            logger.warning("Document worker will retry (%s)", type(exc).__name__)
        try:
            await asyncio.wait_for(wakeup.wait(), timeout=10)
        except TimeoutError:
            pass
