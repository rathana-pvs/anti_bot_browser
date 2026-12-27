"""Jobs on a phone that stayed disconnected end with their batch (backend/services/phone_offline_skip.py)."""

from backend.services import android_devices, network_recovery, phone_offline_skip as skip

AFTER = skip.OFFLINE_SKIP_AFTER_S
PHONES = {"p_a": "PHONEA", "p_b": "PHONEB", "p_pc": None}


def job(execution_id, profile_id, status="pending", **extra):
    return {"execution_id": execution_id, "profile_id": profile_id, "status": status, "stage": status,
            "stage_history": [{"stage": status, "timestamp": "2026-12-27T00:00:00+00:00"}], **extra}


def queue(*executions, **batch):
    return {"daily_batches": [{"batch_id": "b1", "posts": [{"post_id": "p_1", "executions": list(executions)}],
                               **batch}]}


def stranded(q, offline=None):
    offline = {"PHONEB": AFTER + 1} if offline is None else offline
    return skip.stranded_executions(q, PHONES.get, lambda serial: offline.get(serial, 0.0))


def test_a_disconnected_phone_waits_while_the_rest_of_the_batch_is_still_running():
    assert stranded(queue(job("e1", "p_a"), job("e2", "p_b"))) == []
    assert stranded(queue(job("e1", "p_a", "running"), job("e2", "p_b"))) == []


def test_once_the_rest_of_the_batch_is_done_its_jobs_are_skipped():
    q = queue(job("e1", "p_a", "published"), job("e2", "p_b"), job("e3", "p_b"), job("e4", "p_a", "failed_before_publish"))
    assert stranded(q) == ["e2", "e3"]
    assert skip.mark_skipped(q, {"e2", "e3"}, now="2026-12-27T02:00:00+00:00") == ["e2", "e3"]
    executions = q["daily_batches"][0]["posts"][0]["executions"]
    assert executions[1]["status"] == executions[1]["stage"] == "skipped_phone_offline"
    assert executions[1]["ended_at"] == "2026-12-27T02:00:00+00:00"
    assert executions[1]["stage_history"][-1]["reason"] == "phone_offline_at_batch_end"
    assert executions[0]["status"] == "published"  # finished jobs are left as they are


def test_a_phone_away_for_less_than_ten_minutes_is_not_skipped():
    q = queue(job("e1", "p_a", "published"), job("e2", "p_b"))
    assert stranded(q, {"PHONEB": AFTER - 1}) == []
    assert stranded(q, {"PHONEB": AFTER}) == ["e2"]


def test_every_phone_gone_skips_them_all_after_the_grace_period():
    q = queue(job("e1", "p_a"), job("e2", "p_b"))
    assert stranded(q, {"PHONEA": AFTER, "PHONEB": AFTER}) == ["e1", "e2"]


def test_a_pc_job_still_waiting_keeps_the_batch_open():
    assert stranded(queue(job("e1", "p_pc"), job("e2", "p_b"))) == []


def test_a_job_re_run_by_hand_waits_for_its_phone():
    rerun = job("e2", "p_b")
    rerun["stage_history"].append({"stage": "pending", "timestamp": "x", "reason": "manual_retry"})
    q = queue(job("e1", "p_a", "published"), rerun)
    assert stranded(q) == []  # it can still run here: the batch is not done either


def test_a_job_that_failed_before_posting_and_waits_again_can_be_skipped():
    q = queue(job("e1", "p_a", "published"), job("e2", "p_b", started_at="2026-12-27T00:10:00+00:00", retry_count=1))
    assert stranded(q) == ["e2"]


def test_cloud_jobs_are_left_to_the_cloud_and_do_not_hold_the_batch_open():
    q = queue(job("e1", "p_a", "published"), job("e2", "p_b"), job("e3", "p_a", cloud_attempt_id="c1"))
    assert stranded(q) == ["e2"]
    assert skip.mark_skipped(q, {"e3"}) == []


def test_a_paused_batch_skips_nothing():
    assert stranded(queue(job("e1", "p_a", "published"), job("e2", "p_b"), paused=True)) == []


def test_a_job_with_a_lease_or_an_active_network_recovery_is_never_skipped():
    leased = job("e2", "p_b", scheduler_lease={"lease_id": "l1"})
    recovering = job("e3", "p_b", network_recovery={"state": "waiting_network"})
    assert stranded(queue(job("e1", "p_a", "published"), leased)) == []
    assert stranded(queue(job("e1", "p_a", "published"), recovering)) == []
    done_recovery = job("e4", "p_b", network_recovery={"state": "stopped"})
    assert stranded(queue(job("e1", "p_a", "published"), done_recovery)) == ["e4"]


def test_recovery_states_match_network_recovery():
    assert skip.ACTIVE_RECOVERY_STATES == network_recovery.ACTIVE_STATES


def test_mark_skipped_checks_each_job_again():
    q = queue(job("e1", "p_b", "running"), job("e2", "p_b"))
    assert skip.mark_skipped(q, {"e1", "e2"}) == ["e2"]


class Listing:
    def __init__(self, devices):
        self.devices_now = devices

    def raw_devices(self):
        if self.devices_now is None:
            raise android_devices.AdbError("adb server not running")
        return self.devices_now


def _real_offline_setup(monkeypatch, listing):
    clock = [1000.0]
    monkeypatch.setattr(android_devices, "phone_connected_now", REAL_PHONE_CONNECTED_NOW)
    monkeypatch.setattr(android_devices, "_client", lambda: listing)
    monkeypatch.setattr(android_devices, "load_store",
                        lambda: {"devices": {"PHONEA": {"aliases": ["PHONEA"]}, "PHONEB": {"aliases": ["PHONEB"]}}})
    monkeypatch.setattr(android_devices.time, "monotonic", lambda: clock[0])
    return clock


REAL_PHONE_CONNECTED_NOW = android_devices.phone_connected_now


def test_offline_time_counts_from_when_the_phone_was_first_seen_gone(monkeypatch):
    listing = Listing([{"serial": "PHONEA", "state": "device"}])
    clock = _real_offline_setup(monkeypatch, listing)
    assert android_devices.offline_for_s("PHONEB") == 0.0  # first seen gone just now
    clock[0] += AFTER + 5
    assert android_devices.offline_for_s("PHONEB") >= AFTER
    assert android_devices.offline_for_s("PHONEA") == 0.0
    # Back for a moment, then gone again: the count starts over.
    listing.devices_now = [{"serial": "PHONEA", "state": "device"}, {"serial": "PHONEB", "state": "device"}]
    clock[0] += 20
    assert android_devices.offline_for_s("PHONEB") == 0.0
    listing.devices_now = [{"serial": "PHONEA", "state": "device"}]
    clock[0] += 20
    assert android_devices.offline_for_s("PHONEB") < 60


def test_adb_itself_not_answering_counts_as_no_phone_offline(monkeypatch):
    clock = _real_offline_setup(monkeypatch, Listing(None))
    assert android_devices.offline_for_s("PHONEB") == 0.0
    clock[0] += AFTER * 3
    assert android_devices.offline_for_s("PHONEB") == 0.0


def test_one_listing_asks_no_phone_for_its_serial(monkeypatch):
    calls = []

    class Client:
        def raw_devices(self):
            calls.append("devices -l")
            return [{"serial": "PHONEA", "state": "device"}, {"serial": "PHONEB", "state": "offline"}]

        def devices(self):
            raise AssertionError("the full listing asks every phone for its serial")
    _real_offline_setup(monkeypatch, Client())
    assert android_devices.phone_offline("PHONEA") is False
    assert android_devices.phone_offline("PHONEB") is True
    assert calls == ["devices -l"]


def test_the_dispatcher_step_writes_the_skip_to_the_queue(tmp_path, monkeypatch):
    from backend.services import queue_service
    monkeypatch.setattr(queue_service, "QUEUE_FILE", tmp_path / "queue.json")
    assert queue_service.save_posting_queue(queue(job("e1", "p_a", "published"), job("e2", "p_b")))
    monkeypatch.setattr(skip, "_serial_of", PHONES.get)
    monkeypatch.setattr(android_devices, "offline_for_s", lambda serial: AFTER + 1 if serial == "PHONEB" else 0.0)
    assert skip.skip_jobs_on_disconnected_phones() == ["e2"]
    saved = queue_service.load_posting_queue()["daily_batches"][0]["posts"][0]["executions"]
    assert [e["status"] for e in saved] == ["published", "skipped_phone_offline"]
    assert skip.skip_jobs_on_disconnected_phones() == []  # nothing left to skip; the queue is not written again
