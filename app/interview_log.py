"""One searchable trace per voice connection or interview HTTP request."""
import asyncio
import logging
import time
from contextlib import contextmanager
from uuid import UUID, uuid4

from fastapi import HTTPException, WebSocketDisconnect

logger = logging.getLogger("app.interview")
SLOW_SECONDS = 15


class InterviewLog:
    def __init__(self, mode: str, conversation_id: UUID | str | None):
        self.mode = mode
        self.trace = uuid4().hex[:12]
        self.turn = 0
        self.stage = "connect"
        self.identify(conversation_id)

    def identify(self, conversation_id: UUID | str | None):
        # The incoming WebSocket path can contain arbitrary text.
        try:
            self.interview = str(UUID(str(conversation_id)))
        except ValueError:
            self.interview = "unknown"

    def event(self, event: str, *, level=logging.INFO, start=None, **fields):
        # Only pass fixed labels, counters and safe metadata. Never include exception
        # messages, provider payloads, credentials or transcript text.
        if start is not None:
            fields["duration_ms"] = round((time.monotonic() - start) * 1000)
        logger.log(
            level, "interview=%s trace=%s mode=%s turn=%d event=%s%s",
            self.interview, self.trace, self.mode, self.turn, event,
            "".join(f" {key}={value}" for key, value in fields.items()),
        )

    def failure(self, stage: str, exc: Exception, *, start=None, **fields):
        frame = exc.__traceback__
        if frame:
            while frame.tb_next:
                frame = frame.tb_next
            code = frame.tb_frame.f_code
            filename = code.co_filename.rsplit("/", 1)[-1]
            fields["at"] = f"{filename}:{code.co_name}:{frame.tb_lineno}"
        status = getattr(exc, "status_code", None)
        if isinstance(status, int):
            fields["status"] = status
        self.event(
            stage + ".failed", level=logging.ERROR, start=start,
            error=type(exc).__name__, **fields,
        )

    @contextmanager
    def step(self, stage: str, *, level=logging.INFO, **fields):
        """Warn once during a long wait, even if the operation never returns."""
        self.stage = stage
        start = time.monotonic()
        self.event(stage + ".started", level=level, **fields)

        def slow():
            self.event(stage + ".slow", level=logging.WARNING, start=start, **fields)

        timer = asyncio.get_running_loop().call_later(SLOW_SECONDS, slow)
        try:
            yield
        except (asyncio.CancelledError, WebSocketDisconnect):
            self.event(stage + ".interrupted", start=start, **fields)
            raise
        except HTTPException as exc:
            self.event(stage + ".rejected", level=logging.WARNING, start=start,
                       status=exc.status_code, **fields)
            raise
        except Exception as exc:
            self.failure(stage, exc, start=start, **fields)
            self.stage = stage + ".failed"
            raise
        else:
            self.event(stage + ".completed", level=level, start=start, **fields)
        finally:
            timer.cancel()
