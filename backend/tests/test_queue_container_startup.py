"""Run queue workers through startup so ownership and readiness cannot conflict."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from backend.services import automation_service as svc
from backend.services import queue_service
from backend.tests.queue_fakes import patch_queue_loads


@pytest.mark.parametrize("worker,post_type,kind", [
    ("preparation", "photo", "preparer"),
    ("item", "warming", "preparer"),
    ("item", "photo", "publisher"),
])
@pytest.mark.parametrize("startup_fails", [False, True])
def test_queue_worker_reaches_container_startup(monkeypatch, worker, post_type, kind, startup_fails):
    lease = {"lease_id": "lease-test", "kind": kind}
    execution = {
        "execution_id": "exec-test", "profile_id": "profile-test",
        "status": "running", "scheduler_lease": lease,
        "preparation_mode": "brief",
    }
    post = {"type": post_type, "executions": [execution], "scrolls": 4}
    queue = {"daily_batches": [{"posts": [post]}]}
    claim = Mock(return_value={
        "targetExec": execution, "targetPost": post,
        "leaseId": "lease-test", "lease": lease,
    })
    monkeypatch.setattr(svc, "claim_queue_execution", claim)
    patch_queue_loads(monkeypatch, svc, lambda: queue)
    monkeypatch.setattr(svc, "save_posting_queue", Mock(return_value=True))
    patch_queue_loads(monkeypatch, queue_service, lambda: queue)
    monkeypatch.setattr(queue_service, "save_posting_queue", Mock(return_value=True))
    monkeypatch.setattr(svc, "active_automation_tasks", {})
    monkeypatch.setattr(svc, "resolve_brain_pin", lambda *_: None)
    monkeypatch.setattr(svc, "automation_worker_env", lambda: {})
    monkeypatch.setattr(svc, "_delayed_dispatch", AsyncMock())
    monkeypatch.setattr(svc, "stop_profile_container_after_report", AsyncMock(return_value={"stopped": True}))
    ready = AsyncMock(
        side_effect=RuntimeError("Docker startup failed") if startup_fails else None,
        return_value={"started": True, "status": "running"},
    )
    monkeypatch.setattr(svc, "ensure_profile_container_ready", ready)
    status = "published" if post_type == "photo" and worker == "item" else "completed"
    proc = SimpleNamespace(
        stdout=SimpleNamespace(read=AsyncMock(side_effect=[
            ('{"status": "' + status + '", "success": true}\n').encode(), b"",
        ])),
        stderr=SimpleNamespace(read=AsyncMock(return_value=b"")),
        wait=AsyncMock(return_value=0),
    )
    spawn = AsyncMock(return_value=proc)
    monkeypatch.setattr(svc.asyncio, "create_subprocess_exec", spawn)

    async def run():
        token = svc.lifecycle.OWNER_TOKEN.set("owner-test")
        try:
            if worker == "preparation":
                return await svc._execute_queue_preparation_inner("exec-test")
            return await svc._execute_queue_item_inner("exec-test", kind)
        finally:
            svc.lifecycle.OWNER_TOKEN.reset(token)

    result = asyncio.run(run())

    ready.assert_awaited_once_with("profile-test")
    claim.assert_called_once_with("exec-test", kind)
    record = svc.active_automation_tasks["profile-test"]
    assert record["container_owner_token"] == "owner-test"
    assert record["lifecycle_active"] is False
    if startup_fails:
        spawn.assert_not_awaited()
        assert result["success"] is False
        assert execution["status"] == "failed_before_publish"
        assert "Docker startup failed" in execution["error"]
        assert record["status"] == "failed"
    else:
        spawn.assert_awaited_once()
        args = spawn.await_args.args
        assert args[args.index("--task") + 1] == ("preparation" if worker == "preparation" else ("warming" if post_type == "warming" else "post"))
        assert record["container_started_by_queue"] is True
        assert result["success"] is True
        assert execution["status"] == ("ready" if worker == "preparation" else status)


@pytest.mark.parametrize("before, records", [("stopped", True), ("running", False), ("paused", False)])
def test_automation_start_clears_restart_needed(monkeypatch, before, records):
    """A container that automation starts fresh runs the saved settings."""
    import backend.services.automation_service as svc

    statuses = iter([before, "running", "running"])
    monkeypatch.setattr(svc, "get_container_status", lambda *_a, **_k: next(statuses, "running"))
    monkeypatch.setattr(svc, "run_profile_lifecycle_action", AsyncMock(return_value=""))
    monkeypatch.setattr(svc.lifecycle, "mark_used", lambda *_a: None)
    chk = SimpleNamespace(communicate=AsyncMock(return_value=(b"12345\n", b"")), returncode=0)
    monkeypatch.setattr(svc.asyncio, "create_subprocess_exec", AsyncMock(return_value=chk))
    recorded = []
    monkeypatch.setattr(svc, "record_effective_profile_environment", recorded.append)

    asyncio.run(svc.ensure_profile_container_ready("profile-test"))

    assert recorded == (["profile-test"] if records else [])


def test_a_finished_warming_visit_saves_its_page_reading(monkeypatch, tmp_path):
    from backend.services import facebook_page
    (tmp_path / "profile-test").mkdir()
    monkeypatch.setattr(facebook_page, "PROFILES_DIR", tmp_path)
    lease = {"lease_id": "lease-test", "kind": "preparer"}
    execution = {"execution_id": "exec-test", "profile_id": "profile-test", "status": "running", "scheduler_lease": lease}
    post = {"type": "warming", "executions": [execution], "scrolls": 4}
    queue = {"daily_batches": [{"posts": [post]}]}
    monkeypatch.setattr(svc, "claim_queue_execution", Mock(return_value={
        "targetExec": execution, "targetPost": post, "leaseId": "lease-test", "lease": lease}))
    for module in (svc, queue_service):
        patch_queue_loads(monkeypatch, module, lambda: queue)
        monkeypatch.setattr(module, "save_posting_queue", Mock(return_value=True))
    monkeypatch.setattr(svc, "active_automation_tasks", {})
    monkeypatch.setattr(svc, "resolve_brain_pin", lambda *_: None)
    monkeypatch.setattr(svc, "automation_worker_env", lambda: {})
    monkeypatch.setattr(svc, "_delayed_dispatch", AsyncMock())
    monkeypatch.setattr(svc, "stop_profile_container_after_report", AsyncMock(return_value={"stopped": True}))
    monkeypatch.setattr(svc, "ensure_profile_container_ready", AsyncMock(return_value={"started": True, "status": "running"}))
    line = '{"status": "completed", "success": true, "account_snapshot": {"name": "News 429M", "kind": "page", "followers": 3400}}\n'
    proc = SimpleNamespace(stdout=SimpleNamespace(read=AsyncMock(side_effect=[line.encode(), b""])),
                           stderr=SimpleNamespace(read=AsyncMock(return_value=b"")), wait=AsyncMock(return_value=0))
    monkeypatch.setattr(svc.asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))

    async def run():
        token = svc.lifecycle.OWNER_TOKEN.set("owner-test")
        try:
            return await svc._execute_queue_item_inner("exec-test", "preparer")
        finally:
            svc.lifecycle.OWNER_TOKEN.reset(token)

    assert asyncio.run(run())["success"] is True
    assert execution["status"] == "completed"
    saved = facebook_page.load("profile-test")
    assert saved["name"] == "News 429M" and saved["followers"] == 3400 and saved["execution_id"] == "exec-test"


def test_page_info_retry_completes_without_starting_a_container_when_all_fields_are_done(monkeypatch):
    from backend.services import android_jobs, page_info

    lease = {"lease_id": "lease-test", "kind": "preparer"}
    execution = {"execution_id": "exec-test", "profile_id": "profile-test",
                 "status": "running", "scheduler_lease": lease}
    post = {"type": "warming", "warming_options": {"page_info": True}, "executions": [execution]}
    queue = {"daily_batches": [{"posts": [post]}]}
    monkeypatch.setattr(svc, "claim_queue_execution", lambda *_: {
        "targetExec": execution, "targetPost": post, "leaseId": "lease-test", "lease": lease})
    monkeypatch.setattr(android_jobs, "phone_of", lambda _: None)
    monkeypatch.setattr(svc, "load_queue_for", lambda _: queue)
    monkeypatch.setattr(svc, "save_posting_queue", Mock(return_value=True))
    monkeypatch.setattr(svc, "_delayed_dispatch", AsyncMock())
    monkeypatch.setattr(svc, "ensure_profile_container_ready", AsyncMock())
    message = "This Page already has every chosen field."
    monkeypatch.setattr(page_info, "runner_plan_file", Mock(side_effect=page_info.AlreadyFilled(message)))
    monkeypatch.setattr(page_info, "record_result", Mock())

    result = asyncio.run(svc._execute_queue_item_inner("exec-test", "preparer"))

    assert result == {"success": True, "status": "completed"}
    assert execution["status"] == "completed" and execution["error"] is None
    assert execution["logs"] == [message]
    page_info.record_result.assert_called_once_with("profile-test", "exec-test", "completed", None, None)
    svc.ensure_profile_container_ready.assert_not_awaited()


@pytest.mark.parametrize("last_stage,expected", [
    ("published", "uncertain"),        # killed during the post-publish linger
    ("publish_authorized", "uncertain"),
    ("composing", "failed_before_publish"),
])
def test_a_runner_killed_after_post_is_never_retryable(monkeypatch, last_stage, expected):
    lease = {"lease_id": "lease-test", "kind": "publisher"}
    execution = {"execution_id": "exec-test", "profile_id": "profile-test", "status": "running", "scheduler_lease": lease}
    post = {"type": "reel", "executions": [execution]}
    queue = {"daily_batches": [{"posts": [post]}]}
    monkeypatch.setattr(svc, "claim_queue_execution", Mock(return_value={
        "targetExec": execution, "targetPost": post, "leaseId": "lease-test", "lease": lease}))
    for module in (svc, queue_service):
        patch_queue_loads(monkeypatch, module, lambda: queue)
        monkeypatch.setattr(module, "save_posting_queue", Mock(return_value=True))
    monkeypatch.setattr(svc, "persist_queue_execution_stage", Mock())
    monkeypatch.setattr(svc, "active_automation_tasks", {})
    monkeypatch.setattr(svc, "resolve_brain_pin", lambda *_: None)
    monkeypatch.setattr(svc, "automation_worker_env", lambda: {})
    monkeypatch.setattr(svc, "_delayed_dispatch", AsyncMock())
    monkeypatch.setattr(svc, "stop_profile_container_after_report", AsyncMock(return_value={"stopped": True}))
    monkeypatch.setattr(svc, "ensure_profile_container_ready", AsyncMock(return_value={"started": True, "status": "running"}))
    stages = ["preparing", "composing", "ready_to_publish", "publish_authorized", "publish_clicked", "verifying", "published"]
    stages = stages[:stages.index(last_stage) + 1]
    out = "".join(f"[t] [profile-test] [STAGE] Execution stage: {s}\n" for s in stages).encode()
    proc = SimpleNamespace(stdout=SimpleNamespace(read=AsyncMock(side_effect=[out, b""])),
                           stderr=SimpleNamespace(read=AsyncMock(return_value=b"")), wait=AsyncMock(return_value=-15))
    monkeypatch.setattr(svc.asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))

    async def run():
        token = svc.lifecycle.OWNER_TOKEN.set("owner-test")
        try:
            return await svc._execute_queue_item_inner("exec-test", "publisher")
        finally:
            svc.lifecycle.OWNER_TOKEN.reset(token)

    asyncio.run(run())
    assert execution["status"] == expected
    assert svc.active_automation_tasks["profile-test"]["status"] == expected.replace("failed_before_publish", "failed")
