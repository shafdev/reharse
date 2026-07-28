# backend/app/main.py
#
# FastAPI application entry point.
# Routers for WebSocket and REST are added here as components are built.

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import db
from .config import get_settings

settings = get_settings()

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.connect()
    yield
    await db.disconnect()


app = FastAPI(
    title="Voice Interview Coach API",
    version="0.1.0",
    description="AI-powered voice interview coach with persisted voice and text conversations",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health", tags=["health"])
async def health() -> dict:
    """Health check endpoint. Returns 200 when the server is running."""
    return {"status": "ok", "env": settings.app_env}


from .api.conversations import router as conversations_router
from .api.ws_test import test_router

app.include_router(conversations_router)
app.include_router(test_router)
