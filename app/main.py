# backend/app/main.py
#
# FastAPI application entry point.
# Routers for WebSocket and REST are added here as components are built.

import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from httpx import AsyncClient

from . import db, material_worker, materials
from .api.browser_session import router as browser_session_router
from .api.conversations import router as conversations_router
from .api.ws_test import test_router
from .config import get_settings

settings = get_settings()

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.connect()
    try:
        async with AsyncClient(timeout=6, follow_redirects=False) as auth_http:
            app.state.auth_http = auth_http
            app.state.materials_wakeup = asyncio.Event()
            worker = asyncio.create_task(material_worker.run(app.state.materials_wakeup))
            try:
                yield
            finally:
                worker.cancel()
                with suppress(asyncio.CancelledError):
                    await worker
    finally:
        await db.disconnect()


app = FastAPI(
    title="Voice Interview Coach API",
    version="0.1.0",
    description="AI-powered voice interview coach with persisted voice and text conversations",
    lifespan=lifespan,
)

@app.get("/health", tags=["health"])
async def health() -> dict:
    """Health check endpoint. Returns 200 when the server is running."""
    return {"status": "ok", "env": settings.app_env}


app.include_router(browser_session_router)
app.include_router(conversations_router)
app.include_router(materials.router)
app.include_router(test_router)
frontend = Path(__file__).resolve().parent.parent / "frontend"


@app.get("/conversations/{conversation_id}", include_in_schema=False)
@app.get("/settings", include_in_schema=False)
@app.get("/settings/", include_in_schema=False)
@app.get("/login", include_in_schema=False)
@app.get("/login/", include_in_schema=False)
async def frontend_page() -> FileResponse:
    return FileResponse(frontend / "index.html")


app.mount("/", StaticFiles(directory=frontend, html=True), name="frontend")
