"""A phone proxy change that stops part-way holds only its own account, never the whole phone."""
from contextlib import contextmanager

import pytest

from backend.core.resources import phone_reservations
from backend.services import account_hold, android_devices, android_network, android_ownership, proxy_service
from backend.services.adb_client import AdbError
from backend.stores import accounts as account_store
from backend.stores import proxy_operations, sql_proxies

SERIAL = "PIXEL"


class Database:
    @contextmanager
    def transaction(self):
        yield


@pytest.fixture
def world(tmp_path, monkeypatch):
    profiles = tmp_path / "profiles"
    monkeypatch.setattr(android_ownership, "PROFILES_DIR", profiles)
    for profile_id in ("profile_001", "profile_002"):
        (profiles / profile_id).mkdir(parents=True)
        account_store.write(profiles / profile_id, {"id": profile_id, "name": profile_id})
    operations: dict[str, dict] = {}

    def record(database, kind, key, state, intent, outcome=None, *, start=False):
        operations[f"{kind}:{key}"] = {"state": state, "intent": intent, "outcome": outcome or {}}
        return True

    def unfinished(database, kind):
        return [(key.split(":", 1)[1], op["state"], op["intent"], op["outcome"]) for key, op in operations.items()
                if key.startswith(kind + ":") and op["state"] not in ("abandoned", "settled")]

    def open_phone_move(database, profile_id):
        return next(((key,) for key, op in operations.items() if op["state"] not in ("abandoned", "settled")
                     and op["intent"]["profile_id"] == profile_id), None)

    monkeypatch.setattr(proxy_operations, "record", record)
    monkeypatch.setattr(proxy_operations, "unfinished", unfinished)
    monkeypatch.setattr(proxy_operations, "open_phone_move", open_phone_move)
    monkeypatch.setattr(sql_proxies, "reserve", lambda *a, **k: None)
    pool = {"old": {"id": "old", "host": "1.1.1.1", "port": 1}, "new": {"id": "new", "host": "2.2.2.2", "port": 2}}
    monkeypatch.setattr(proxy_service, "pool_by_id", lambda: pool)
    monkeypatch.setattr(proxy_service, "limit_of", lambda entry: 1)
    released = []
    monkeypatch.setattr(proxy_service, "release_proxy", lambda profile_id: released.append(profile_id))
    monkeypatch.setattr(android_ownership, "_with_user", lambda client, serial, user_id, action: action())
    monkeypatch.setattr(android_ownership, "_link_proxy", lambda *a, **k: None)
    monkeypatch.setattr(android_network, "_account", lambda profile_id: (
        account_store.read(profiles / profile_id), {"device_serial": SERIAL, "android_user_id": 11}, None))
    state = {"kept": "old", "try": None}
    monkeypatch.setattr(android_ownership, "agent_call", lambda *a, **k: {"kept": state["kept"]})
    monkeypatch.setattr(android_network, "evaluate_status", lambda status, entry: (
        "tunnel_on" if status["kept"] == entry["id"] else "other", None))

    def try_proxy(client, serial, user_id, entry):
        if state["try"] == "crash":
            raise AdbError("adb: device offline")
        return {"applied": True, "exit": {"ip": "2.2.2.2"}}
    monkeypatch.setattr(android_ownership, "_try_proxy", try_proxy)
    monkeypatch.setattr(android_ownership, "database_for", lambda *a, **k: Database())

    def hold_note(profile_id):
        return (account_hold.on_hold(account_store.read(profiles / profile_id)) or {}).get("note")

    state.update(operations=operations, released=released, hold_note=hold_note,
                 move=lambda profile_id="profile_001": android_ownership._replace_phone_proxy(
                     Database(), profile_id, "new", pool["old"], object(), SERIAL, 11))
    return state


def _only_operation(world):
    (key, op), = world["operations"].items()
    return key, op


def test_a_proxy_change_that_breaks_off_holds_its_account_and_frees_the_phone(world):
    world["try"] = "crash"
    with pytest.raises(AdbError):
        world["move"]()
    _, op = _only_operation(world)
    assert op["state"] == "needs_review"
    assert world["hold_note"]("profile_001") == android_ownership.PROXY_REVIEW_NOTE
    assert android_devices.job_on(SERIAL) is None  # the phone's other users keep running their jobs
    assert world["hold_note"]("profile_002") is None


def test_a_hold_the_person_set_keeps_its_own_note(world, tmp_path):
    path = android_ownership.PROFILES_DIR / "profile_001"
    config = account_store.read(path)
    account_hold.hold(config, "Changing the proxy", account_hold.datetime.now(account_hold.timezone.utc))
    account_store.write(path, config)
    world["try"] = "crash"
    with pytest.raises(AdbError):
        world["move"]()
    assert world["hold_note"]("profile_001") == "Changing the proxy"


def test_startup_moves_an_older_phone_wide_hold_onto_the_account(world):
    holder = "proxy_move:abc"
    world["operations"][holder] = {"state": "needs_review", "outcome": {},
                                   "intent": {"profile_id": "profile_001", "phone": SERIAL, "user_id": 11,
                                              "proxy_id": "new", "old_proxy_id": "old"}}
    phone_reservations.acquire(SERIAL, holder, recovery=phone_reservations.REVIEW)
    phone_reservations.interrupt(SERIAL, holder)
    android_ownership.reconcile_proxy_moves()
    assert android_devices.job_on(SERIAL) is None
    assert world["hold_note"]("profile_001") == android_ownership.PROXY_REVIEW_NOTE
    assert world["operations"][holder]["state"] == "needs_review"  # still to be checked


def test_startup_leaves_a_lifted_hold_lifted_and_another_holder_alone(world):
    world["operations"]["proxy_move:abc"] = {"state": "needs_review", "outcome": {},
                                             "intent": {"profile_id": "profile_001", "phone": SERIAL, "user_id": 11,
                                                        "proxy_id": "new", "old_proxy_id": "old"}}
    phone_reservations.acquire(SERIAL, "queue:other", profile_id="profile_002")
    android_ownership.reconcile_proxy_moves()
    assert android_devices.job_on(SERIAL) == "queue:other"
    assert world["hold_note"]("profile_001") is None


def test_startup_after_a_crash_mid_change_holds_only_the_account(world):
    holder = "proxy_move:abc"
    world["operations"][holder] = {"state": "external_running", "outcome": {},
                                   "intent": {"profile_id": "profile_001", "phone": SERIAL, "user_id": 11,
                                              "proxy_id": "new", "old_proxy_id": "old"}}
    phone_reservations.acquire(SERIAL, holder, recovery=phone_reservations.REVIEW)
    android_ownership.reconcile_proxy_moves()
    assert world["operations"][holder]["state"] == "needs_review"
    assert android_devices.job_on(SERIAL) is None
    assert world["hold_note"]("profile_001") == android_ownership.PROXY_REVIEW_NOTE


def test_trying_again_settles_the_unfinished_change_first_and_ends_its_hold(world):
    world["try"] = "crash"
    with pytest.raises(AdbError):
        world["move"]()
    first, _ = _only_operation(world)
    world["try"], world["kept"] = None, "old"  # the companion app kept the old proxy
    world["move"]()
    assert world["operations"][first]["state"] == "abandoned"
    assert [op["state"] for key, op in world["operations"].items() if key != first] == ["settled"]
    assert world["hold_note"]("profile_001") is None
    assert android_devices.job_on(SERIAL) is None


def test_an_unconfirmed_proxy_keeps_the_account_held_but_not_the_phone(world):
    world["try"] = "crash"
    with pytest.raises(AdbError):
        world["move"]()
    world["try"], world["kept"] = None, "unknown"
    with pytest.raises(AdbError, match="could not confirm"):
        world["move"]()
    assert [op["state"] for op in world["operations"].values()] == ["needs_review"]
    assert world["hold_note"]("profile_001") == android_ownership.PROXY_REVIEW_NOTE
    assert android_devices.job_on(SERIAL) is None


def test_the_phones_page_check_also_ends_the_hold(world):
    holder = "proxy_move:abc"
    world["operations"][holder] = {"state": "needs_review", "outcome": {},
                                   "intent": {"profile_id": "profile_001", "phone": SERIAL, "user_id": 11,
                                              "proxy_id": "new", "old_proxy_id": "old"}}
    android_ownership._free_phone_for_review(world["operations"][holder]["intent"], holder)
    world["kept"] = "new"
    android_ownership.review_proxy_move(SERIAL, holder)
    assert world["operations"][holder]["state"] == "settled"
    assert world["hold_note"]("profile_001") is None
