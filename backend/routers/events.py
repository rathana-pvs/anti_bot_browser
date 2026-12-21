"""Authenticated, loopback-only post-commit invalidations for the desktop."""

import asyncio
from contextlib import contextmanager
import hmac
import ipaddress
import json
import os

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from backend.db.runtime import active_domains
from backend.security import TOKEN_HEADER


router = APIRouter()


class EventHub:
    def __init__(self, loop):
        self.loop = loop
        self.sequence = 0
        self.topics = {}
        self.waiters = set()

    def committed(self, changes):
        self.loop.call_soon_threadsafe(self.publish, tuple(changes))

    def publish(self, topics):
        self.sequence += 1
        self.topics.update((topic, self.sequence) for topic in topics)
        for waiter in self.waiters:
            waiter.set()

    async def stream(self):
        def frame(cursor, payload):
            return f"id: {cursor}\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n"

        cursor = self.sequence
        waiter = asyncio.Event()
        self.waiters.add(waiter)
        try:
            yield frame(cursor, {"sequence": cursor, "sync": True, "domains": sorted(active_domains())})
            deadline = self.loop.time() + 55
            while self.loop.time() < deadline:
                waiter.clear()
                current = self.sequence
                if current != cursor:
                    topics = sorted(topic for topic, version in self.topics.items() if version > cursor)
                    cursor = current
                    yield frame(cursor, {"sequence": cursor, "topics": topics})
                else:
                    try:
                        await asyncio.wait_for(waiter.wait(), timeout=min(12, max(0, deadline - self.loop.time())))
                    except TimeoutError:
                        yield ": keep-alive\n\n"
        finally:
            self.waiters.discard(waiter)


@contextmanager
def attach(app, database):
    hub = EventHub(asyncio.get_running_loop())
    app.state.database_events = hub
    unsubscribe = database.on_change(hub.committed)
    try:
        yield
    finally:
        unsubscribe()
        app.state.database_events = None


@router.get("/api/events")
async def events(request: Request):
    try:
        local = request.client is not None and ipaddress.ip_address(request.client.host).is_loopback
    except ValueError:
        local = False
    expected = os.environ.get("MANAGER_API_TOKEN") or ""
    supplied = request.headers.get(TOKEN_HEADER) or ""
    if (not local or request.headers.get("x-manager-web-gateway") or not expected
            or not hmac.compare_digest(expected.encode(), supplied.encode())):
        raise HTTPException(status_code=403, detail="An authenticated local desktop session is required")
    hub = getattr(request.app.state, "database_events", None)
    if hub is None:
        raise HTTPException(status_code=503, detail="Database events are unavailable")
    return StreamingResponse(hub.stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
