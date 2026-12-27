"""A pause (or any change made under the claim lock) is never wiped by a phone job's stage write that
read the queue just before it (the batch pause that "didn't work", December 2026)."""

import threading

from backend.services import batch_edit, queue_service


def _queue():
    return {"daily_batches": [{"batch_id": "b1", "posts": [{"post_id": "p1", "executions": [
        {"execution_id": "e1", "profile_id": "p_a", "status": "running", "stage": "running",
         "stage_history": [], "scheduler_lease": {"lease_id": "L1"}}]}]}]}


def _pause():
    def change():
        queue = queue_service.load_posting_queue()
        batch_edit.set_paused(queue["daily_batches"][0], True)
        assert queue_service.save_posting_queue(queue)
    queue_service.with_queue_claim_lock(change)


def test_a_pause_made_while_a_stage_is_being_saved_is_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(queue_service, "QUEUE_FILE", tmp_path / "queue.json")
    monkeypatch.setattr(queue_service, "QUEUE_CLAIM_LOCK_FILE", tmp_path / "queue.claim.lock")
    monkeypatch.setattr(queue_service, "get_scheduler_config", lambda: {"lease_ttl_ms": 60000})
    assert queue_service.save_posting_queue(_queue())

    real_find = queue_service.find_queue_execution
    pauser = threading.Thread(target=_pause)

    def find_then_let_the_pause_try(queue, execution_id):
        # The stage writer has read its copy: the pause arrives right now.
        pauser.start()
        pauser.join(timeout=0.5)  # with the lock it waits for the stage write; without it, it gets in first
        return real_find(queue, execution_id)
    monkeypatch.setattr(queue_service, "find_queue_execution", find_then_let_the_pause_try)
    assert queue_service.persist_queue_execution_stage("e1", "publish_clicked", lease_id="L1")
    monkeypatch.setattr(queue_service, "find_queue_execution", real_find)
    pauser.join(timeout=5)

    saved = queue_service.load_posting_queue()["daily_batches"][0]
    assert saved.get("paused") is True
    assert saved["posts"][0]["executions"][0]["stage"] == "publish_clicked"
