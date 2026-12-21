import json
from pathlib import Path
import sys

AUTOMATION = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AUTOMATION))
sys.path.insert(1, str(AUTOMATION.parent))

import replay_recognition_failures as replay  # noqa: E402
from backend.db.accounts_domain import ACCOUNTS  # noqa: E402
from backend.db.core import Database  # noqa: E402
from backend.db.cutover import cutover_settings  # noqa: E402
from backend.db.domain_cutover import import_domain  # noqa: E402
from backend.db.migrate import application_migrations, migrate  # noqa: E402
from backend.db.queue_domain import QUEUE  # noqa: E402


def _runtime(tmp_path):
    data = tmp_path / "data"
    (tmp_path / "profiles/profile_001").mkdir(parents=True)
    (tmp_path / "profiles/profile_001/config.json").write_text('{"id":"profile_001"}')
    data.mkdir()
    (data / "posting_queue.json").write_text(json.dumps({"daily_batches": [
        {"batch_id": "day", "posts": [{"post_id": "post", "type": "photo", "executions": [
            {"execution_id": "failed", "profile_id": "profile_001", "status": "failed",
             "error": "photo_button_not_found", "details_stored": True}]}]}]}))
    (data / "queue_details").mkdir()
    (data / "queue_details/failed.json").write_text('{"execution_id":"failed","logs":["typed caption"]}')
    return data


def _failed(queue):
    return queue["daily_batches"][0]["posts"][0]["executions"][0]


def test_replay_reads_the_legacy_queue_file_before_cutover(tmp_path):
    _runtime(tmp_path)
    assert _failed(replay.load_queue(tmp_path))["error"] == "photo_button_not_found"


def test_replay_reads_the_queue_and_logs_from_the_database_after_cutover(tmp_path):
    data = _runtime(tmp_path)
    database = Database(data / "app.sqlite3")
    migrate(database, application_migrations())
    cutover_settings(database)
    import_domain(tmp_path, database, ACCOUNTS)
    import_domain(tmp_path, database, QUEUE)
    assert not (data / "posting_queue.json").exists()
    execution = _failed(replay.load_queue(tmp_path))
    assert execution["error"] == "photo_button_not_found"
    assert execution["logs"] == ["typed caption"]
