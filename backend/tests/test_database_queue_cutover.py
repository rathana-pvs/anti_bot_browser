import json

import pytest

from backend.db.accounts_domain import ACCOUNTS
from backend.db.core import Database
from backend.db.cutover import cutover_settings
from backend.db.domain_cutover import export_domain, import_domain
from backend.db.migrate import application_migrations, migrate
from backend.db.queue_domain import QUEUE
from backend.db.runtime import bind
from backend.services import queue_service
from backend.services.queue_scheduler import DEFAULT_SCHEDULER_CONFIG
from backend.stores import sql_queue


def test_queue_cutover_keeps_repeated_post_ids_and_fences_writes(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    profile = tmp_path / "profiles/profile_001"
    profile.mkdir(parents=True)
    (profile / "config.json").write_text('{"id":"profile_001"}')
    path = data / "posting_queue.json"
    path.write_text(json.dumps({"daily_batches": [
        {"batch_id": "first", "posts": [{"post_id": "repeat", "type": "photo", "executions": [
            {"execution_id": "first-exec", "profile_id": "profile_001", "status": "ready"}]}]},
        {"batch_id": "other", "posts": [{"post_id": "repeat", "type": "photo", "executions": [
            {"execution_id": "history", "profile_id": "missing", "status": "published", "details_stored": True}]}]},
    ]}))
    sidecars = data / "queue_details"
    sidecars.mkdir()
    (sidecars / "history.json").write_text('{"execution_id":"history","logs":["legacy line"]}')
    monkeypatch.setattr(queue_service, "QUEUE_FILE", path)
    database = Database(data / "app.sqlite3")
    migrate(database, application_migrations())
    cutover_settings(database)
    import_domain(tmp_path, database, ACCOUNTS)
    import_domain(tmp_path, database, QUEUE)
    assert not path.exists()
    with bind(database):
        queue = queue_service.load_posting_queue()
        assert [batch["posts"][0]["post_id"] for batch in queue["daily_batches"]] == ["repeat", "repeat"]
        assert queue_service.execution_logs(queue_service.find_queue_execution(queue, "history")["execution"]) == ["legacy line"]
        execution = queue_service.find_queue_execution(queue, "first-exec")["execution"]
        execution.update(status="running", scheduler_lease={"lease_id": "lease", "owner_id": "backend"})
        assert queue_service.save_posting_queue(queue)
        assert queue_service.persist_queue_execution_stage("first-exec", "ready_to_publish", lease_id="lease")
        assert queue_service.persist_queue_execution_stage("first-exec", "ready_to_publish", lease_id="lease")
        assert not sql_queue.record_evidence(database, "first-exec", "wrong", "profile_001", "/proof")
        assert not sql_queue.record_evidence(database, "first-exec", "lease", "wrong-account", "/proof")
        assert sql_queue.record_evidence(database, "first-exec", "lease", "profile_001", "/proof")
        assert sql_queue.record_evidence(database, "first-exec", "lease", "profile_001", "/proof")
        lease = sql_queue.heartbeat(database, "first-exec", "lease", DEFAULT_SCHEDULER_CONFIG, 1_800_000_000_000)
        assert lease["owner_id"] == "backend" and lease["expires_at"] > lease["heartbeat_at"]
        with database.read() as db:
            history, evidence = db.execute("SELECT stage_history,evidence FROM queue_executions "
                                           "WHERE execution_id='first-exec'").fetchone()
            assert [item["stage"] for item in json.loads(history)] == ["ready_to_publish"]
            assert json.loads(evidence) == ["/proof"]
        old = queue_service.load_posting_queue()
        latest = queue_service.load_posting_queue()
        queue_service.find_queue_execution(latest, "first-exec")["execution"].update(status="needs_review", scheduler_lease=None)
        assert queue_service.save_posting_queue(latest)
        assert not queue_service.persist_queue_execution_stage("first-exec", "published", lease_id="lease")
        assert not sql_queue.record_evidence(database, "first-exec", "lease", "profile_001", "/late")
        assert sql_queue.heartbeat(database, "first-exec", "lease", DEFAULT_SCHEDULER_CONFIG, 1_800_000_000_100) is None
        queue_service.find_queue_execution(old, "first-exec")["execution"]["status"] = "published"
        with pytest.raises(sql_queue.QueueConflict):
            sql_queue.save(database, old)
        after = queue_service.load_posting_queue()
        after["daily_batches"].pop(0)
        with pytest.raises(sql_queue.QueueConflict, match="unresolved"):
            sql_queue.save(database, after)
    export_domain(tmp_path, database, QUEUE, ())
    assert json.loads(path.read_text())["daily_batches"][0]["posts"][0]["executions"][0]["status"] == "needs_review"
