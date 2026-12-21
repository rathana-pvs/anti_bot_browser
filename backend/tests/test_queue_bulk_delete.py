"""Removing several queue items at once keeps running and unresolved work."""
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from backend.routers import queue as router
from backend.tests.queue_fakes import patch_queue_loads


def setup_queue(monkeypatch, executions):
    queue = {"daily_batches": [{"posts": [{"type": "reel", "executions": executions}]}]}
    save = Mock(return_value=True)
    patch_queue_loads(monkeypatch, router, lambda: queue)
    monkeypatch.setattr(router, "save_posting_queue", save)
    monkeypatch.setattr(router, "with_queue_claim_lock", lambda callback: callback())
    return queue, save


def test_removes_failed_items_and_keeps_running_and_unresolved(monkeypatch):
    queue, save = setup_queue(monkeypatch, [
        {"execution_id": "a", "status": "failed_before_publish"},
        {"execution_id": "b", "status": "failed"},
        {"execution_id": "run", "status": "running"},
        {"execution_id": "unsure", "status": "uncertain"},
        {"execution_id": "other", "status": "failed"},
    ])
    result = router.delete_executions({"execution_ids": ["a", "b", "run", "unsure", "missing"]})
    assert result["removed"] == ["a", "b"]
    assert sorted(result["locked"]) == ["run", "unsure"]
    assert result["not_found"] == ["missing"]
    left = [e["execution_id"] for e in queue["daily_batches"][0]["posts"][0]["executions"]]
    assert left == ["run", "unsure", "other"]
    save.assert_called_once()


def test_unconfirmed_posts_are_removed_only_when_asked(monkeypatch):
    queue, _ = setup_queue(monkeypatch, [
        {"execution_id": "unsure", "status": "uncertain", "network_recovery": {"state": "waiting_review"}},
        {"execution_id": "clicked", "status": "failed", "stage": "publish_clicked"},
        {"execution_id": "run", "status": "running"},
        {"execution_id": "leased", "status": "needs_review", "scheduler_lease": {"lease_id": "l"}},
        {"execution_id": "cloud", "status": "uncertain", "cloud_attempt_id": "a"},
    ])
    ids = ["unsure", "clicked", "run", "leased", "cloud"]
    assert router.delete_executions({"execution_ids": ids})["removed"] == []
    result = router.delete_executions({"execution_ids": ids, "include_unconfirmed": True})
    assert result["removed"] == ["unsure", "clicked"]
    assert sorted(result["locked"]) == ["cloud", "leased", "run"]
    left = [e["execution_id"] for e in queue["daily_batches"][0]["posts"][0]["executions"]]
    assert left == ["run", "leased", "cloud"]


def test_nothing_removed_does_not_save(monkeypatch):
    _, save = setup_queue(monkeypatch, [{"execution_id": "run", "status": "running"}])
    assert router.delete_executions({"execution_ids": ["run"]})["removed"] == []
    save.assert_not_called()


def test_rejects_bad_payload(monkeypatch):
    setup_queue(monkeypatch, [])
    with pytest.raises(HTTPException):
        router.delete_executions({"execution_ids": "a"})
