import asyncio
from collections import Counter
from contextlib import closing
import json
from threading import Event

import pytest
from fastapi import FastAPI, HTTPException, Request

from backend.db.account_import import historical_account
from backend.db.accounts_domain import ACCOUNTS
from backend.db.backup import backup
from backend.db.core import Database
from backend.db.cutover import cutover_settings
from backend.db.domain_cutover import export_domain, import_domain
from backend.db.library_domains import PAGE, PAGE_LIBRARY, PHONE, PHONE_LIBRARY
from backend.db.migrate import application_migrations, migrate
from backend.db.queue_domain import QUEUE
from backend.db.reconcile import restore
from backend.db.runtime import bind
from backend.core.jobs import maintenance_jobs
from backend.core.resources import phone_reservations
from backend.modules.page_manager import library as pages
from backend.modules.page_manager import restore as page_restore
from backend.modules.phone_manager import library as phones
from backend.routers.events import EventHub, events
from backend.security import TOKEN_HEADER
from backend.services import container_lifecycle, proxy_service, webshare_service
from backend.stores import accounts
from backend.worker.journal import Journal


def _database(root, *domains):
    data = root / "data"
    data.mkdir(exist_ok=True)
    database = Database(data / "app.sqlite3")
    migrate(database, application_migrations())
    cutover_settings(database)
    for domain in domains:
        import_domain(root, database, domain)
    return database


def test_accounts_domain_retires_owned_files_as_one_generation(tmp_path, monkeypatch):
    profile = tmp_path / "profiles/profile_001"
    profile.mkdir(parents=True)
    accounts.write(profile, {"id": "profile_001", "name": "PC account"})
    data = tmp_path / "data"
    data.mkdir()
    pool_file = tmp_path / "proxies/proxy_pool.json"
    pool_file.parent.mkdir()
    pool_file.write_text('[{"id":"p","host":"proxy.invalid","port":1080}]')
    monkeypatch.setattr(proxy_service, "PROXY_POOL_FILE", pool_file)
    monkeypatch.setattr(container_lifecycle, "OWNERS_FILE", data / "container_owners.json")
    monkeypatch.setattr(phone_reservations, "RESERVATIONS_FILE", data / "phone_reservations.json")
    monkeypatch.setattr(maintenance_jobs, "JOBS_FILE", data / "maintenance_jobs.json")
    database = _database(tmp_path, ACCOUNTS)
    with bind(database):
        proxy_service.assign_proxy_by_id("profile_001", "p")
        config = accounts.read(profile)
        config["network"] = {"mode": "pool", "proxy_id": "p"}
        accounts.write(profile, config)
        token = container_lifecycle.acquire("profile_001", "manual:test")
        assert not container_lifecycle.heartbeat("profile_001", "other-token")
        assert container_lifecycle.heartbeat("profile_001", token)
        acquired, _ = phone_reservations.acquire("test-phone", "test-restore", recovery=phone_reservations.REVIEW)
        assert acquired and not phone_reservations.acquire("test-phone", "other-holder")[0]
        phone_reservations.interrupt("test-phone", "test-restore")
        assert not phone_reservations.release("test-phone", "test-restore")
        assert phone_reservations.holder("test-phone")["state"] == "interrupted"
        assert not (profile / "config.json").exists() and not pool_file.exists()
        assert container_lifecycle.snapshot()["profile_001"]["execution_id"] == "manual:test"
    export_domain(tmp_path, database, ACCOUNTS, ())
    assert accounts.read(profile)["network"]["proxy_id"] == "p"
    assert json.loads(pool_file.read_text())[0]["profile_ids"] == ["profile_001"]
    assert json.loads((data / "phone_reservations.json").read_text())["reservations"][0]["state"] == "interrupted"


def test_libraries_keep_archive_and_persist_mutations_after_reverse_cutover(tmp_path, monkeypatch):
    monkeypatch.setattr(pages, "LIBRARY_DIR", (tmp_path / PAGE).parent)
    monkeypatch.setattr(phones, "LIBRARY_DIR", (tmp_path / PHONE).parent)
    with closing(phones._connect()):
        pass
    pages.create_page("10001", "Before cutover")
    database = _database(tmp_path, ACCOUNTS, QUEUE, PHONE_LIBRARY, PAGE_LIBRARY)
    with bind(database):
        assert not (tmp_path / PHONE).exists() and not (tmp_path / PAGE).exists()
        archive = tmp_path / "backup.tar.gz"
        archive.write_bytes(b"archive fixture")
        saved = phones.register("job-A", archive, {"phone": "test-phone", "user_id": 12})
        row = phones.get(saved["id"])
        assert {field: row[field] for field in saved} == saved
        pages.update_page("10001", {"name": "After cutover"})
        pages.add_admin("10001", "10002")
    export_domain(tmp_path, database, PAGE_LIBRARY, ())
    export_domain(tmp_path, database, PHONE_LIBRARY, ("page_library",))
    assert pages.get_page("10001")["name"] == "After cutover"
    assert pages.pages_by_admin({"10002"})["10002"][0]["page_id"] == "10001"
    assert phones.get(saved["id"])["sha256"] == saved["sha256"]
    assert phones.archive_path(saved).read_bytes() == b"archive fixture"


def test_page_restore_watcher_uses_bound_database_until_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr(pages, "LIBRARY_DIR", (tmp_path / PAGE).parent)
    pages.create_page("10001", "Page fixture")
    database = _database(tmp_path, ACCOUNTS, QUEUE, PHONE_LIBRARY, PAGE_LIBRARY)
    settled = Event()

    def check_running_restore():
        assert pages.restores(state="running")[0]["job_id"] == "resume"
        settled.set()

    monkeypatch.setattr(page_restore, "settle", check_running_restore)
    monkeypatch.setattr(page_restore, "WATCH_SECONDS", .01)
    with bind(database):
        pages.add_restore({"job_id": "resume", "page_id": "10001", "uid": "10002",
                           "phone": "fixture", "user_id": 12, "user_serial": 20, "account_name": "Admin",
                           "state": "running", "created": 0})
        page_restore.watch_if_running()
        try:
            assert settled.wait(2)
        finally:
            page_restore.stop_watching()
    assert not (tmp_path / PAGE).exists()


def test_event_stream_delivers_commits_after_initial_snapshot(tmp_path):
    database = _database(tmp_path, ACCOUNTS)

    async def scenario():
        hub = EventHub(asyncio.get_running_loop())
        unsubscribe = database.on_change(hub.committed)
        stream = hub.stream()
        try:
            with bind(database):
                assert json.loads((await anext(stream)).split("data: ")[1]) == {
                    "domains": ["accounts", "settings"], "sequence": 0, "sync": True}
                with pytest.raises(ValueError), database.transaction():
                    database.changed("rolled_back")
                    raise ValueError("rollback")
                with database.transaction():
                    database.changed("accounts")
                    database.changed("proxy_pool")
                change = await asyncio.wait_for(anext(stream), 1)
                assert json.loads(change.split("data: ")[1]) == {
                    "sequence": 1, "topics": ["accounts", "proxy_pool"]}
        finally:
            await stream.aclose()
            unsubscribe()

    asyncio.run(scenario())


def test_event_stream_requires_loopback_and_local_token(monkeypatch):
    monkeypatch.setenv("MANAGER_API_TOKEN", "test-token")
    app = FastAPI()

    def request(host, *headers):
        return Request({"type": "http", "app": app, "client": (host, 8000), "headers": list(headers)})

    async def check():
        local_token = (TOKEN_HEADER.lower().encode(), b"test-token")
        app.state.database_events = EventHub(asyncio.get_running_loop())
        for denied in (request("127.0.0.1"), request("192.0.2.1", local_token),
                       request("127.0.0.1", local_token, (b"x-manager-web-gateway", b"1"))):
            with pytest.raises(HTTPException) as failure:
                await events(denied)
            assert failure.value.status_code == 403
        response = await events(request("::1", local_token))
        assert response.media_type == "text/event-stream"
        await response.body_iterator.aclose()

    asyncio.run(check())


def test_webshare_timeout_without_receipt_does_not_repeat_provider_post(tmp_path, monkeypatch):
    database = _database(tmp_path, ACCOUNTS)
    monkeypatch.setattr(proxy_service, "PROXY_POOL_FILE", tmp_path / "proxies/proxy_pool.json")
    monkeypatch.setattr(webshare_service, "already_replaced", lambda *_: None)
    monkeypatch.setattr(webshare_service, "find_webshare_proxy", lambda *_: {"country_code": "US"})
    posts = []

    def change(ip, *_):
        posts.append(ip)
        raise TimeoutError("provider response lost")

    monkeypatch.setattr(webshare_service, "_replace", change)
    proxy = {"id": "proxy-a", "host": "example.invalid", "port": 1080}
    with pytest.raises(TimeoutError):
        webshare_service._replace_durably(database, proxy, "fake", None)
    with pytest.raises(webshare_service.WebshareError, match="previous replacement"):
        webshare_service._replace_durably(database, proxy, "fake", None)
    assert posts == ["example.invalid"]


def test_corruption_restore_revokes_lease_and_retains_newer_cloud_journal(tmp_path):
    database = _database(tmp_path, ACCOUNTS, QUEUE)
    data = database.path.parent
    with database.transaction() as db:
        historical_account(db, set(), "profile_001", "pc", Counter())
        db.execute("INSERT INTO queue_batches VALUES ('b',0,'','{}',0)")
        db.execute("INSERT INTO queue_posts VALUES ('p','post','b','photo',0,'{}',0,0)")
        db.execute("""INSERT INTO queue_executions(execution_id,post_id,profile_id,position,status,
                   lease_owner,lease_token,cloud_lease_token,updated_at)
                   VALUES ('local','p','profile_001',0,'running','before',5,'cloud-token',0)""")
    with closing(database.connect()) as db:
        saved = backup(db, data / "db-backups/fixture.sqlite3")
    journal = Journal(data / "worker/journal.sqlite3")
    journal.db.execute("""INSERT INTO attempts(id,token,job,local_id,profile_id,sequence)
                       VALUES ('remote','server-token','{}','new-execution','profile_001',3)""")
    journal.db.commit()
    journal.close()
    intents = data / "publish-intents"
    intents.mkdir()
    (intents / "local.json").write_text("{}")
    database.path.write_bytes(b"corrupt")
    restore(data, saved)
    with database.read() as db:
        rows = dict((row[0], tuple(row)[1:]) for row in db.execute(
            "SELECT execution_id,status,lease_owner,lease_token,cloud_lease_token FROM queue_executions"))
        assert rows == {"local": ("uncertain", None, 6, "cloud-token"),
                        "new-execution": ("needs_review", None, 0, "server-token")}
    journal = Journal(data / "worker/journal.sqlite3")
    assert journal.get("remote")["sequence"] == 3
    journal.close()
