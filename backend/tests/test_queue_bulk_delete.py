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


def test_unconfirmed_posts_are_removed_from_the_sql_store_when_asked(tmp_path, monkeypatch):
    """The store has its own guard against removing unresolved rows: a confirmed bulk removal gets through
    it, while a plain save that drops one is still refused."""
    import json

    from backend.db.accounts_domain import ACCOUNTS
    from backend.db.core import Database
    from backend.db.cutover import cutover_settings
    from backend.db.domain_cutover import import_domain
    from backend.db.migrate import application_migrations, migrate
    from backend.db.queue_domain import QUEUE
    from backend.db.runtime import bind
    from backend.services import queue_service
    from backend.stores import sql_queue

    data = tmp_path / "data"
    data.mkdir()
    path = data / "posting_queue.json"
    path.write_text(json.dumps({"daily_batches": [{"batch_id": "b", "posts": [{"post_id": "p", "type": "reel", "executions": [
        {"execution_id": "unsure", "profile_id": "profile_001", "status": "uncertain"},
        {"execution_id": "failed", "profile_id": "profile_002", "status": "failed"},
        {"execution_id": "kept", "profile_id": "profile_003", "status": "uncertain"},
    ]}]}]}))
    monkeypatch.setattr(queue_service, "QUEUE_FILE", path)
    database = Database(data / "app.sqlite3")
    migrate(database, application_migrations())
    cutover_settings(database)
    import_domain(tmp_path, database, ACCOUNTS)
    import_domain(tmp_path, database, QUEUE)
    with bind(database):
        queue = queue_service.load_posting_queue()
        queue["daily_batches"][0]["posts"][0]["executions"].pop(0)
        with pytest.raises(sql_queue.QueueConflict, match="unresolved"):
            sql_queue.save(database, queue)
        result = router.delete_executions({"execution_ids": ["unsure", "failed"], "include_unconfirmed": True})
        assert sorted(result["removed"]) == ["failed", "unsure"]
        left = queue_service.load_posting_queue()["daily_batches"][0]["posts"][0]["executions"]
        assert [e["execution_id"] for e in left] == ["kept"]
