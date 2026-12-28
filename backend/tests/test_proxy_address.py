"""Host-name proxies (Decodo: isp.decodo.com) reach a phone as the IPv4 address they look up to."""
import json
import socket

import pytest

from backend.services import android_network, android_ownership, proxy_address, proxy_service

GATEWAY = "95.177.122.114"
DECODO = {"id": "dec1", "host": "isp.decodo.com", "port": 10001, "username": "user-1", "password": "pw",
          "exit_ip": "9.9.9.9", "source_id": "src_decodo", "profile_ids": []}
STATUS = {"service_running": True, "tunnel_up": True, "engine_running": True, "always_on": True, "lockdown": True}


@pytest.fixture(autouse=True)
def dns(monkeypatch):
    proxy_address._cache.clear()
    lookups = []

    def getaddrinfo(host, port, family=0, type=0, *args):
        lookups.append(host)
        if host == "isp.decodo.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (GATEWAY, 0))]
        raise socket.gaierror("no such host")

    monkeypatch.setattr(proxy_address.socket, "getaddrinfo", getaddrinfo)
    return lookups


def test_phone_host_keeps_an_ip_and_resolves_a_name(dns):
    assert proxy_address.phone_host("9.142.198.36") == "9.142.198.36"
    assert proxy_address.phone_host("isp.decodo.com") == GATEWAY
    assert proxy_address.phone_host("isp.decodo.com") == GATEWAY
    assert dns == ["isp.decodo.com"]  # looked up once, then cached


def test_phone_host_says_when_the_name_does_not_look_up():
    with pytest.raises(ValueError, match="couldn't look up the IP address of nowhere.invalid"):
        proxy_address.phone_host("nowhere.invalid")


def test_same_host_matches_the_looked_up_ip_only():
    assert proxy_address.same_host("isp.decodo.com", GATEWAY)
    assert proxy_address.same_host("9.1.1.1", "9.1.1.1")
    assert not proxy_address.same_host("isp.decodo.com", "1.2.3.4")
    assert not proxy_address.same_host("9.1.1.1", "9.1.1.2")


def test_phone_is_given_the_ip_not_the_name():
    assert android_ownership._proxy_args(DECODO) == {"host": GATEWAY, "port": 10001, "username": "user-1", "password": "pw"}


def test_tunnel_on_a_resolved_ip_is_the_accounts_proxy():
    assert android_network.evaluate_status({**STATUS, "proxy": f"{GATEWAY}:10001"}, DECODO) == ("tunnel_on", None)
    state, reason = android_network.evaluate_status({**STATUS, "proxy": f"{GATEWAY}:10002"}, DECODO)
    assert state == "blocked" and "not this account's isp.decodo.com:10001" in reason


def test_a_phone_reporting_the_ip_matches_the_named_pool_entry(tmp_path, monkeypatch):
    pool = tmp_path / "pool.json"
    pool.write_text(json.dumps([DECODO]))
    monkeypatch.setattr(proxy_service, "PROXY_POOL_FILE", pool)
    monkeypatch.setattr(proxy_service, "database_for", lambda *a, **k: None)
    match = proxy_service.find_proxy(GATEWAY, 10001, "user-1")
    assert match and match["id"] == "dec1"
    assert proxy_service.find_proxy(GATEWAY, 10001, "user-2") is None
