"""The recent queue: hot paths read only batches with open or recent work."""
from datetime import datetime, timedelta, timezone
import json

import pytest

from backend.db.accounts_domain import ACCOUNTS
from backend.db.core import Database
from backend.db.cutover import cutover_settings
from backend.db.domain_cutover import import_domain
from backend.db.migrate import application_migrations, migrate
from backend.db.queue_domain import QUEUE
from backend.db.runtime import bind
from backend.services import queue_service
from backend.stores import sql_queue


def _iso(days_ago):
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()


def _batch(batch_id, days_ago, execution):
    stamp = _iso(days_ago)
    execution = {"profile_id": "profile_001", "scheduled_at": stamp, "stage_updated_at": stamp, **execution}
    return {"batch_id": batch_id, "name": batch_id, "created_at": stamp,
            "posts": [{"post_id": f"{batch_id}-post", "type": "photo", "executions": [execution]}]}


@pytest.fixture
def database(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    profile = tmp_path / "profiles/profile_001"
    profile.mkdir(parents=True)
    (profile / "config.json").write_text('{"id":"profile_001"}')
    path = data / "posting_queue.json"
    path.write_text(json.dumps({"daily_batches": [
        _batch("old", 40, {"execution_id": "old-exec", "status": "published"}),
        _batch("old_failed", 40, {"execution_id": "failed-exec", "status": "failed_before_publish"}),
        _batch("old_comment", 40, {"execution_id": "comment-exec", "status": "published",
                                   "first_comment_status": "phone_pending"}),
        _batch("old_skipped", 40, {"execution_id": "skipped-exec", "status": "skipped_auth_required"}),
        _batch("yesterday", 1, {"execution_id": "yesterday-exec", "status": "published"}),
        _batch("current", 0, {"execution_id": "current-exec", "status": "pending"}),
    ]}))
    monkeypatch.setattr(queue_service, "QUEUE_FILE", path)
    db = Database(data / "app.sqlite3")
    migrate(db, application_migrations())
    cutover_settings(db)
    import_domain(tmp_path, db, ACCOUNTS)
    import_domain(tmp_path, db, QUEUE)
    with bind(db):
        yield db


def _ids(queue):
    return [batch["batch_id"] for batch in queue["daily_batches"]]


def test_recent_queue_skips_settled_history_but_keeps_open_work(database):
    recent = queue_service.load_recent_queue()
    assert recent.partial
    # Old work that still needs the user (a failure, a pending phone comment) stays.
    assert _ids(recent) == ["old_failed", "old_comment", "yesterday", "current"]
    assert not queue_service.load_posting_queue().partial


def test_saving_a_recent_queue_keeps_unloaded_batches_and_their_order(database):
    recent = queue_service.load_recent_queue()
    queue_service.find_queue_execution(recent, "current-exec")["execution"]["note"] = "edited"
    recent["daily_batches"].append({"batch_id": "new", "created_at": _iso(0), "posts": [
        {"post_id": "new-post", "type": "photo", "executions": [
            {"execution_id": "new-exec", "profile_id": "profile_001", "status": "pending"}]}]})
    assert queue_service.save_posting_queue(recent)

    full = queue_service.load_posting_queue()
    assert _ids(full) == ["old", "old_failed", "old_comment", "old_skipped", "yesterday", "current", "new"]
    assert queue_service.find_queue_execution(full, "current-exec")["execution"]["note"] == "edited"
    assert queue_service.find_queue_execution(full, "old-exec")["execution"]["status"] == "published"

    # Removing a loaded batch from a recent snapshot deletes only that batch.
    recent = queue_service.load_recent_queue()
    recent["daily_batches"] = [batch for batch in recent["daily_batches"] if batch["batch_id"] != "new"]
    assert queue_service.save_posting_queue(recent)
    assert _ids(queue_service.load_posting_queue()) == ["old", "old_failed", "old_comment", "old_skipped",
                                                         "yesterday", "current"]


def test_a_recent_queue_still_conflicts_with_a_newer_write(database):
    stale = queue_service.load_recent_queue()
    latest = queue_service.load_posting_queue()
    queue_service.find_queue_execution(latest, "current-exec")["execution"]["status"] = "cancelled"
    assert queue_service.save_posting_queue(latest)
    queue_service.find_queue_execution(stale, "current-exec")["execution"]["note"] = "late"
    with pytest.raises(sql_queue.QueueConflict):
        sql_queue.save(database, stale)


def test_load_queue_for_falls_back_to_the_full_queue_for_old_work(database):
    assert queue_service.load_queue_for("current-exec").partial
    old = queue_service.load_queue_for("old-exec")
    assert not old.partial
    assert queue_service.find_queue_execution(old, "old-exec")


@pytest.mark.parametrize("finished_days", [0, 2])
def test_limited_queue_list_matches_one_built_from_the_full_history(database, monkeypatch, finished_days):
    from backend.routers import queue as queue_router

    recent = queue_router.queue_snapshot(finished_days)
    monkeypatch.setattr(queue_router, "load_recent_queue", lambda days: queue_service.load_posting_queue())
    full = queue_router.queue_snapshot(finished_days)
    for body in (recent, full):
        body.pop("telemetry_summary")  # covers the executions read, by design
    assert recent == full
    assert {item["execution_id"] for item in recent["executions"]} >= {"failed-exec", "current-exec"}
    assert recent["history"]["older_finished"] >= 3


def test_recent_filter_states_mirror_their_sources():
    from backend.routers.queue import SETTLED_STATUSES
    from backend.services import android_jobs, network_recovery

    assert set(sql_queue.OPEN_RECOVERY_STATES) == network_recovery.ACTIVE_STATES
    assert {android_jobs.COMMENT_PENDING, android_jobs.COMMENT_RUNNING} <= set(sql_queue.OPEN_COMMENT_STATES)
    assert set(sql_queue.SETTLED_STATUSES) == SETTLED_STATUSES
