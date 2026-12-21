import asyncio
import json
import logging

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from backend.observability import JsonFormatter, RequestLoggingMiddleware


def test_json_formatter_includes_correlation_fields():
    record = logging.LogRecord("test", logging.INFO, __file__, 1, "done", (), None)
    record.request_id = "req-1"
    record.execution_id = "exec-1"
    payload = json.loads(JsonFormatter().format(record))
    assert payload["message"] == "done"
    assert payload["request_id"] == "req-1"
    assert payload["execution_id"] == "exec-1"


def test_request_id_is_returned_and_preserved():
    app = FastAPI()

    @app.get("/health")
    async def health():
        return {"ok": True}

    app.add_middleware(RequestLoggingMiddleware)

    async def run():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            return await client.get("/health", headers={"X-Request-ID": "client-request"})

    response = asyncio.run(run())
    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "client-request"


def test_unsafe_request_id_is_replaced():
    app = FastAPI()

    @app.get("/health")
    async def health():
        return {"ok": True}

    app.add_middleware(RequestLoggingMiddleware)

    async def run():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            return await client.get("/health", headers={"X-Request-ID": "unsafe value"})

    response = asyncio.run(run())
    assert response.headers["X-Request-ID"] != "unsafe value"
    assert len(response.headers["X-Request-ID"]) == 32


def test_slow_requests_are_recorded_by_route_template_only(tmp_path):
    output = tmp_path / "slow_requests.txt"
    app = FastAPI()

    @app.get("/items/{item_id}")
    async def slow(item_id: str):
        await asyncio.sleep(0.55)
        return {"ok": True}

    @app.get("/fast")
    async def fast():
        return {"ok": True}

    app.add_middleware(RequestLoggingMiddleware, slow_output=output)

    async def run():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.get("/fast")
            await client.get("/items/secret-id?token=abc")

    asyncio.run(run())
    lines = output.read_text().splitlines()
    assert len(lines) == 1
    _, method, route, status, duration = lines[0].split("\t")
    assert (method, route, status) == ("GET", "/items/{item_id}", "200") and int(duration) >= 500
    assert "secret-id" not in lines[0] and "token" not in lines[0]


def test_slow_requests_are_not_recorded_without_the_flag(tmp_path, monkeypatch):
    from backend import config
    from backend.observability import slow_request_output

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    assert slow_request_output() is None
    (tmp_path / "debug_slow_requests").touch()
    assert slow_request_output() == tmp_path / "slow_requests.txt"
