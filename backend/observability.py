"""Structured request logging and correlation IDs for the local API."""

from __future__ import annotations

from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import re
import threading
import time
import uuid

from starlette.types import ASGIApp, Message, Receive, Scope, Send


request_id_context: ContextVar[str] = ContextVar("request_id", default="")
SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


class JsonFormatter(logging.Formatter):
    """Emit one bounded JSON object per log record."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
        }
        request_id = getattr(record, "request_id", None) or request_id_context.get()
        if request_id:
            payload["request_id"] = request_id
        for field in (
            "method", "path", "status_code", "duration_ms", "event",
            "execution_id", "profile_id", "attempt_id", "stage", "error_code",
        ):
            value = getattr(record, field, None)
            if value is not None:
                payload[field] = value
        if record.exc_info:
            payload["exception"] = record.exc_info[0].__name__
        return json.dumps(payload, ensure_ascii=True, separators=(",", ":"))


def configure_structured_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger()
    if any(getattr(handler, "_automat_structured", False) for handler in root.handlers):
        return
    handler = logging.StreamHandler()
    handler._automat_structured = True  # type: ignore[attr-defined]
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    root.setLevel(level)


SLOW_REQUEST_MS = 500
_slow_lock = threading.Lock()


def slow_request_output() -> Path | None:
    """Where slow requests are recorded: ``data/slow_requests.txt`` while ``data/debug_slow_requests``
    exists at startup (delete it and restart to stop), otherwise nowhere."""
    from backend.config import DATA_DIR

    return DATA_DIR / "slow_requests.txt" if (DATA_DIR / "debug_slow_requests").exists() else None


def _route_template(scope: Scope) -> str:
    """The matched route's template (``/api/queue/run-now/{execution_id}``), never the raw path or query."""
    route = scope.get("route")
    return getattr(route, "path", None) or "(unmatched)"


class RequestLoggingMiddleware:
    def __init__(self, app: ASGIApp, slow_output: Path | None = None):
        self.app = app
        self.logger = logging.getLogger("automat.api")
        self.slow_output = slow_output if slow_output is not None else slow_request_output()

    def _record_slow(self, scope: Scope, status_code: int, duration_ms: float) -> None:
        route = _route_template(scope)
        self.logger.warning("slow_request", extra={"event": "slow_request", "method": scope.get("method"),
                                                   "path": route, "status_code": status_code,
                                                   "duration_ms": duration_ms})
        line = f"{datetime.now(timezone.utc).isoformat(timespec='seconds')}\t{scope.get('method')}\t{route}\t{status_code}\t{duration_ms:.0f}\n"
        try:
            with _slow_lock, self.slow_output.open("a", encoding="utf-8") as stream:
                stream.write(line)
        except OSError:
            pass

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        supplied = headers.get(b"x-request-id", b"").decode("ascii", "ignore")
        request_id = supplied if SAFE_REQUEST_ID.fullmatch(supplied) else uuid.uuid4().hex
        token = request_id_context.set(request_id)
        started = time.monotonic()
        status_code = 500

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                response_headers = list(message.get("headers", []))
                response_headers.append((b"x-request-id", request_id.encode("ascii")))
                message = {**message, "headers": response_headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            duration_ms = round((time.monotonic() - started) * 1000, 2)
            self.logger.info(
                "request_completed",
                extra={
                    "event": "request_completed",
                    "request_id": request_id,
                    "method": scope.get("method"),
                    "path": scope.get("path"),
                    "status_code": status_code,
                    "duration_ms": duration_ms,
                },
            )
            # Long-lived streams (the change events) are slow by design.
            if (self.slow_output is not None and duration_ms >= SLOW_REQUEST_MS
                    and not dict(scope.get("headers", [])).get(b"accept", b"").startswith(b"text/event-stream")):
                self._record_slow(scope, status_code, duration_ms)
            request_id_context.reset(token)

