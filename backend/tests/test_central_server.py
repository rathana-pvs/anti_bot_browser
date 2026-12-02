import json
import stat

import pytest

from backend.services import central_server, proxy_service, proxy_sources


class FakeServer:
    """Stands in for the central server's device API."""

    def __init__(self):
        self.leases = {}
        self.free = 3
        self.calls = []
        self.token = None

    def __call__(self, method, url, headers=None, json=None, timeout=None):
        path = url.split("://", 1)[1].split("/", 1)[1]
        path = "/" + path
        self.calls.append((method, path, json))
        auth = (headers or {}).get("Authorization")
        if path == "/api/devices/enroll":
            if json["code"] != "en-good":
                return Response(403, {"error": "This enrollment code is invalid, used or expired"})
            self.token = "dv-token"
            return Response(201, {"token": self.token, "device_id": 7, "user_id": 3})
        if auth != f"Bearer {self.token}":
            return Response(401, {"error": "Missing or invalid device token"})
        if path == "/api/me":
            return Response(200, {"user": {"id": 3, "name": "Alice"}, "device": {"id": 7, "name": "pc", "pc_id": "x"}})
        if path == "/api/proxies/leases" and method == "GET":
            return Response(200, [lease for lease in self.leases.values() if lease["state"] == "active"])
        if path == "/api/proxies/leases" and method == "POST":
            if self.free == 0:
                return Response(503, {"error": "No free proxy is available"})
            self.free -= 1
            lease_id = f"ls_lease{len(self.leases) + 1:08d}"
            self.leases[lease_id] = {"id": lease_id, "state": "active", "device_id": 7, "profile_id": json["profile_id"],
                                     "country_code": json.get("country"),
                                     "proxy": {"type": "socks5", "host": "relay.example", "port": 1080,
                                               "username": lease_id, "password": f"secret-{lease_id}"}}
            return Response(201, self.leases[lease_id])
        if path == "/api/me/inventory" and method == "PUT":
            return Response(200, {"ok": True})
        if path.startswith("/api/proxies/leases/") and method == "DELETE":
            lease = self.leases.get(path.rsplit("/", 1)[1])
            if not lease:
                return Response(404, {"error": "Lease not found"})
            if lease["state"] != "active":
                return Response(409, {"error": "This lease has ended"})
            lease["state"] = "released"
            return Response(200, {"ok": True})
        return Response(404, {"error": "not found"})


class Response:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body


@pytest.fixture
def server(tmp_path, monkeypatch):
    (tmp_path / "proxy_pool.json").write_text("[]")
    monkeypatch.setattr(proxy_service, "PROXY_POOL_FILE", tmp_path / "proxy_pool.json")
    monkeypatch.setattr(proxy_sources, "LEGACY_KEY_FILE", tmp_path / "webshare.json")
    monkeypatch.setattr(central_server, "STATE_FILE", tmp_path / "central_server.json")
    # Reports read phones and profiles; keep them away from this machine's real ones.
    from backend.services import android_devices
    monkeypatch.setattr(central_server, "PROFILES_DIR", tmp_path / "profiles")
    monkeypatch.setattr(android_devices, "DEVICES_FILE", tmp_path / "android_devices.json")
    monkeypatch.setattr(android_devices, "PROFILES_DIR", tmp_path / "profiles")
    fake = FakeServer()
    monkeypatch.setattr(central_server.httpx, "request", fake)
    return fake


def test_connecting_saves_the_device_token_privately_and_never_shows_it(server):
    assert central_server.status()["connected"] is False
    with pytest.raises(central_server.CentralError, match="https://"):
        central_server.connect("http://example.com", "en-good")
    with pytest.raises(central_server.CentralError, match="invalid, used or expired"):
        central_server.connect("https://central.example", "en-bad")
    out = central_server.connect("https://central.example/", "en-good", "Office PC")
    assert out["connected"] and out["url"] == "https://central.example"
    assert out["user"] == {"id": 3, "name": "Alice"} and out["device"]["id"] == 7
    assert "dv-token" not in json.dumps(out)
    assert stat.S_IMODE(central_server.STATE_FILE.stat().st_mode) == 0o600
    enroll = [c for c in server.calls if c[1] == "/api/devices/enroll"][-1][2]
    assert enroll["name"] == "Office PC" and enroll["pc_id"].startswith("pc-")
    assert central_server.gemini_token() == {"base_url": "https://central.example", "token": "dv-token"}

    # Disconnecting forgets the token but keeps the PC id, so enrolling again reuses the same device.
    central_server.disconnect()
    assert central_server.status()["connected"] is False
    with pytest.raises(central_server.CentralError, match="Connect this PC"):
        central_server.gemini_token()
    central_server.connect("https://central.example", "en-good")
    again = [c for c in server.calls if c[1] == "/api/devices/enroll"][-1][2]
    assert again["pc_id"] == enroll["pc_id"]


def test_central_sources_lease_sync_and_return_proxies(server):
    central_server.connect("https://central.example", "en-good")
    source = proxy_sources.create({"name": "Central", "provider": "central", "protocol": "http", "api_key": "ignored"})
    assert source["protocol"] == "socks5" and source["uses_api"] and not source["key_set"]
    assert source["provider_label"] == "Central server"
    with pytest.raises(central_server.CentralError, match="isn't a central server source"):
        central_server.lease_proxies(proxy_sources.DEFAULT_ID, 1)

    # Asking for more than the server has keeps what came and says why it stopped.
    out = central_server.lease_proxies(source["id"], 5, "us")
    assert out["added"] == 3 and out["stopped"] == "No free proxy is available"
    assert all(c[2].get("country") == "US" for c in server.calls if c[0] == "POST" and c[1] == "/api/proxies/leases")
    pool = proxy_service.load_proxy_pool()
    assert [(p["host"], p["port"], p["type"], p["source_id"]) for p in pool] == [("relay.example", 1080, "socks5", source["id"])] * 3
    assert len({p["username"] for p in pool}) == 3 and all(p["password"].startswith("secret-") for p in pool)
    with pytest.raises(central_server.CentralError, match="No free proxy"):
        central_server.lease_proxies(source["id"], 1)

    # Entries share the relay address; accounts get their own entry by username.
    first = proxy_service.assign_proxy("acc-1", source_id=source["id"])
    second = proxy_service.assign_proxy("acc-2", source_id=source["id"])
    assert first["username"] != second["username"]
    phone = proxy_service.hold_phone_proxy("acc-3", "relay.example", 1080, pool[2]["username"], pool[2]["password"])
    assert phone["id"] == pool[2]["id"]

    # The server revokes one lease: sync marks it Poor and no new account may take it.
    server.leases[first["lease_id"]]["state"] = "revoked"
    synced = central_server.sync_source(source["id"])
    assert (synced["active"], synced["ended"], synced["added"]) == (2, 1, 0)
    ended = next(p for p in proxy_service.load_proxy_pool() if p["id"] == first["id"])
    assert ended["lease_ended"] and proxy_service.is_poor(ended)
    with pytest.raises(ValueError, match="ended the lease"):
        proxy_service.assign_proxy_by_id("acc-9", first["id"])

    # A lease this PC lost track of comes back on sync; another device's lease does not.
    server.free = 2
    extra = server("POST", "https://central.example/api/proxies/leases",
                   headers={"Authorization": "Bearer dv-token"}, json={"profile_id": "slot-x"})._body
    other = server("POST", "https://central.example/api/proxies/leases",
                   headers={"Authorization": "Bearer dv-token"}, json={"profile_id": "slot-y"})._body
    other["device_id"] = 99
    synced = central_server.sync_source(source["id"])
    assert synced["added"] == 1
    assert {p["lease_id"] for p in proxy_service.load_proxy_pool()} >= {extra["id"]}
    assert other["id"] not in {p.get("lease_id") for p in proxy_service.load_proxy_pool()}

    # Deleting free entries returns their leases; one already ended on the server counts as returned.
    proxy_service.release_proxy("acc-1")
    restored = next(p for p in proxy_service.load_proxy_pool() if p["lease_id"] == extra["id"])
    result = proxy_service.delete_proxies([first["id"], restored["id"]])
    assert result["leases_returned"] == {"returned": 2, "failed": []}
    assert server.leases[extra["id"]]["state"] == "released"
    assert proxy_sources.import_message(proxy_sources.get(source["id"])).startswith("Central gets its proxies from the central server")


def test_a_lease_without_a_relay_login_is_given_back(server, monkeypatch):
    central_server.connect("https://central.example", "en-good")
    source = proxy_sources.create({"name": "Central", "provider": "central"})
    original = server.__call__

    def no_relay(method, url, **kw):
        response = original(method, url, **kw)
        if method == "POST" and url.endswith("/api/proxies/leases") and response.status_code == 201:
            response._body = {**response._body, "proxy": None}
        return response
    monkeypatch.setattr(central_server.httpx, "request", no_relay)
    with pytest.raises(central_server.CentralError, match="no relay"):
        central_server.lease_proxies(source["id"], 2)
    assert [lease["state"] for lease in server.leases.values()] == ["released"]
    assert proxy_service.load_proxy_pool() == []


def test_leased_proxies_take_their_location_from_the_server(server, monkeypatch):
    central_server.connect("https://central.example", "en-good")
    source = proxy_sources.create({"name": "Central", "provider": "central", "protocol": "socks5"})

    def with_location(method, url, **kwargs):
        response = server(method, url, **kwargs)
        if method == "POST" and url.endswith("/api/proxies/leases") and response.status_code == 201:
            response._body["location"] = {"exit_ip": "203.0.113.9", "country_code": "US", "city": "Sacramento",
                                          "timezone": "America/Los_Angeles", "checked_at": 1_700_000_000_000}
        return response

    monkeypatch.setattr(central_server.httpx, "request", with_location)
    central_server.lease_proxies(source["id"], 2)
    pool = proxy_service.load_proxy_pool()
    assert [(p["exit_ip"], p["city"], p["timezone"], p["geo_source"]) for p in pool] == \
        [("203.0.113.9", "Sacramento", "America/Los_Angeles", "proxy_exit_lookup")] * 2
    assert pool[0]["geo_checked_at"].startswith("2023-11-14")
    assert proxy_service.proxy_timezone(pool[0]["id"]) == "America/Los_Angeles"

    # An entry leased before the server sent locations gets one on the next sync.
    pool[1].update(exit_ip=None, city=None, timezone=None, geo_source="unknown")
    proxy_service.save_proxy_pool(pool)
    central_server.sync_source(source["id"])
    assert next(p for p in proxy_service.load_proxy_pool() if p["id"] == pool[1]["id"])["city"] == "Sacramento"


def test_the_pc_reports_its_phones_accounts_and_lease_use(server, monkeypatch, tmp_path):
    from backend.services import android_devices
    profiles = tmp_path / "profiles"
    for pid in ("web-1", "web-2", "phone-1", "phone-2"):
        (profiles / pid).mkdir(parents=True)
        (profiles / pid / "config.json").write_text("{}")
    monkeypatch.setattr(central_server, "PROFILES_DIR", profiles)
    monkeypatch.setattr(android_devices, "linked_profiles", lambda: [
        {"profile_id": "phone-1", "runtime": {"device_serial": "SERIAL123"}},
        {"profile_id": "phone-2", "runtime": {"device_serial": "SERIAL123"}}])
    monkeypatch.setattr(android_devices, "load_store", lambda: {"devices": {"SERIAL123": {
        "label": "Pixel 6", "manufacturer": "Google", "model": "Pixel 6", "android_version": "17",
        "last_seen": "2026-12-02T06:57:14+00:00"}}})
    monkeypatch.setattr(central_server, "_connected_phones", lambda: {"SERIAL123": "device"})
    monkeypatch.setattr(android_devices, "job_on", lambda serial: "queue-job")
    stages = {"phone-1": {"name": "Page One", "stage": "attention", "reason": "Facebook asked to log in or verify this account."},
              "web-1": {"name": "Web One", "stage": "ready", "reason": "Fine."}}
    monkeypatch.setattr(central_server, "_account_health", lambda: stages)
    central_server.connect("https://central.example", "en-good")
    source = proxy_sources.create({"name": "Central", "provider": "central", "protocol": "socks5"})
    central_server.lease_proxies(source["id"], 1)
    pool = proxy_service.load_proxy_pool()
    pool[0]["profile_ids"] = ["phone-1", "web-1"]
    proxy_service.save_proxy_pool(pool)

    central_server.report_tick()
    method, path, body = server.calls[-1]
    assert (method, path) == ("PUT", "/api/me/inventory")
    phone = body["phones"][0]
    assert phone["id"].startswith("ph_") and "SERIAL123" not in json.dumps(body)
    assert {k: phone[k] for k in ("label", "model", "android", "accounts", "last_seen", "status", "busy")} == \
        {"label": "Pixel 6", "model": "Google Pixel 6", "android": "17", "accounts": 1, "last_seen": 1796194634000,
         "status": "online", "busy": True}
    # Only accounts on a leased proxy are reported: phone-2 and web-2 use other proxies.
    accounts = {a["name"]: a for a in body["account_list"]}
    assert set(accounts) == {"Page One", "Web One"}
    assert accounts["Page One"]["phone"] == phone["id"] and accounts["Page One"]["stage"] == "attention"
    assert accounts["Page One"]["lease"] == pool[0]["lease_id"] and accounts["Web One"]["phone"] is None
    assert all(a["id"].startswith("ac_") for a in accounts.values())
    assert "phone-1" not in {a["id"] for a in accounts.values()}
    assert body["accounts"] == {"browser": 1, "phone": 1}
    assert body["leases"] == {pool[0]["lease_id"]: {"browser": 1, "phones": {phone["id"]: 1}}}

    # Settings shows the last report; sending one by hand returns what it held.
    assert central_server.status()["last_report"] == {**central_server.last_report(), "ok": True, "error": None}
    assert {k: central_server.report_inventory()[k] for k in ("ok", "accounts", "phones")} == {"ok": True, "accounts": 2, "phones": 1}

    # Not connected: nothing is sent and nothing fails.
    central_server.disconnect()
    calls = len(server.calls)
    central_server.report_tick()
    assert len(server.calls) == calls
