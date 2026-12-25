"""An `async def` route runs on the event loop, so a blocking call inside it stalls every request.

Blocking work belongs in a plain `def` route (FastAPI runs it in its thread pool) or behind
`asyncio.to_thread` / `run_in_threadpool`. Passing the function itself to one of those
(`await asyncio.to_thread(load_posting_queue)`) is fine; calling it directly is not.
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ROUTE_FILES = sorted([*ROOT.glob("routers/*.py"), *ROOT.glob("modules/*/router.py")])

# Whole-queue reads and writes, the queue claim (it holds the SQLite writer), proxy pool reads,
# Docker and ADB calls, file copies and process waits.
BLOCKING = {
    "with_queue_claim_lock", "load_posting_queue", "load_recent_queue", "load_queue_for", "queue_overview",
    "save_posting_queue", "load_proxy_pool",
    "get_container_status", "get_container_statuses", "count_running_profile_containers",
    "claim_container_start_admission", "phone_rooted", "phone_offline", "hold_for_job", "copyfileobj",
    # Route helpers that do the above.
    "_set_paused", "_create_batch", "_retry_comment_checks",
}
BLOCKING_QUALIFIED = {("time", "sleep"), ("subprocess", "run"), ("subprocess", "check_output"),
                      ("subprocess", "check_call"), ("subprocess", "call"), ("shutil", "copyfileobj")}
ROUTE_METHODS = {"get", "post", "put", "patch", "delete"}


def _is_route(function: ast.AsyncFunctionDef) -> bool:
    return any(isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr in ROUTE_METHODS
               for d in function.decorator_list)


def _direct_calls(node: ast.AST):
    """Calls made by this function's own body; nested functions run wherever they are called from."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if isinstance(child, ast.Call):
            yield child
        yield from _direct_calls(child)


def _blocking(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Name) and func.id in BLOCKING:
        return func.id
    if isinstance(func, ast.Attribute):
        if func.attr in BLOCKING:
            return func.attr
        if isinstance(func.value, ast.Name) and (func.value.id, func.attr) in BLOCKING_QUALIFIED:
            return f"{func.value.id}.{func.attr}"
    return None


def test_async_routes_do_not_block_the_event_loop():
    found = []
    for path in ROUTE_FILES:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if isinstance(function, ast.AsyncFunctionDef) and _is_route(function):
                for call in _direct_calls(function):
                    name = _blocking(call)
                    if name:
                        found.append(f"{path.relative_to(ROOT.parent)}:{call.lineno} {function.name} calls {name}")
    assert not found, "Blocking calls on the event loop:\n" + "\n".join(found)


def test_guard_sees_a_direct_call_but_not_one_passed_to_a_thread():
    tree = ast.parse(
        "@router.post('/x')\n"
        "async def route():\n"
        "    queue = load_posting_queue()\n"
        "    other = await asyncio.to_thread(load_posting_queue)\n"
        "    def nested():\n"
        "        save_posting_queue(queue)\n"
    )
    route = tree.body[0]
    assert [_blocking(call) for call in _direct_calls(route) if _blocking(call)] == ["load_posting_queue"]


def test_a_route_waiting_for_the_queue_claim_leaves_the_event_loop_free(monkeypatch):
    import asyncio
    import time

    from backend.routers import queue as queue_router

    def slow_claim(callback):
        time.sleep(0.4)  # the scheduler holding the claim
        return {"paused": True}

    monkeypatch.setattr(queue_router, "with_queue_claim_lock", slow_claim)

    async def scenario():
        lags = []

        async def ticker():
            while True:
                started = time.monotonic()
                await asyncio.sleep(0.01)
                lags.append(time.monotonic() - started - 0.01)

        tick = asyncio.create_task(ticker())
        await asyncio.sleep(0.02)
        result = await queue_router.pause_batch("batch")
        await asyncio.sleep(0.03)  # let a tick held up by a stall record it
        tick.cancel()
        return result, max(lags)

    result, worst_lag = asyncio.run(scenario())
    assert result == {"paused": True}
    assert worst_lag < 0.2, f"the event loop stalled for {worst_lag:.2f} s"
