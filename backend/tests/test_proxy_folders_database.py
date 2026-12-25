from backend.db.accounts_domain import ACCOUNTS
from backend.db.core import Database
from backend.db.cutover import cutover_settings
from backend.db.domain_cutover import import_domain
from backend.db.migrate import application_migrations, migrate
from backend.db.runtime import bind
from backend.core.jobs import maintenance_jobs
from backend.core.resources import phone_reservations
from backend.services import container_lifecycle, proxy_service
from backend.stores import accounts, sql_proxies


def test_folder_follows_accounts_that_join_without_a_pool_save(tmp_path, monkeypatch):
    for name in ("profile_001", "profile_002"):
        (tmp_path / "profiles" / name).mkdir(parents=True)
        accounts.write(tmp_path / "profiles" / name, {"id": name, "name": name})
    data = tmp_path / "data"
    data.mkdir()
    pool_file = tmp_path / "proxies/proxy_pool.json"
    pool_file.parent.mkdir()
    pool_file.write_text('[{"id":"p","host":"isp.decodo.com","port":10004},'
                         '{"id":"q","host":"isp.decodo.com","port":10007}]')
    monkeypatch.setattr(proxy_service, "PROXY_POOL_FILE", pool_file)
    monkeypatch.setattr(container_lifecycle, "OWNERS_FILE", data / "container_owners.json")
    monkeypatch.setattr(phone_reservations, "RESERVATIONS_FILE", data / "phone_reservations.json")
    monkeypatch.setattr(maintenance_jobs, "JOBS_FILE", data / "maintenance_jobs.json")
    database = Database(data / "app.sqlite3")
    migrate(database, application_migrations())
    cutover_settings(database)
    import_domain(tmp_path, database, ACCOUNTS)
    with bind(database):
        folders = lambda: {p["id"]: p["group"] for p in proxy_service.load_proxy_pool()}
        assert folders() == {"p": "Available", "q": "Available"}
        # An account's own row names the proxy; the pool itself is not saved.
        sql_proxies.restore(database, "profile_001", "p")
        sql_proxies.reserve(database, "profile_002", "q", 3)
        assert folders() == {"p": "Used", "q": "Used"}
        sql_proxies.restore(database, "profile_001", None)
        assert folders()["p"] == "Available"
