import json
import subprocess

import pytest

from backend.services import decodo_service, proxy_service, proxy_sources


@pytest.fixture
def pool(tmp_path, monkeypatch):
    path = tmp_path / "proxy_pool.json"
    path.write_text(json.dumps([{"id": "p1", "host": "isp.decodo.com", "port": 10002, "username": "u", "password": "pw",
                                 "type": "socks5", "geo_source": "unknown"}]))
    monkeypatch.setattr(proxy_service, "PROXY_POOL_FILE", path)
    monkeypatch.setattr(proxy_sources, "LEGACY_KEY_FILE", tmp_path / "webshare.json")
    return lambda: json.loads(path.read_text())


@pytest.fixture
def decodo(pool):
    return proxy_sources.create({"name": "Decodo ISP", "provider": "decodo"})


def test_a_decodo_source_needs_no_key_and_accepts_pasted_proxies(decodo):
    assert decodo["provider_label"] == "Decodo ISP" and not decodo["key_set"] and not decodo["uses_api"]


def test_ports_become_one_proxy_each_and_skip_those_in_the_pool(decodo, pool):
    checked = []
    result = decodo_service.add_ports(decodo["id"], "isp.decodo.com", 10001, 10004, "user1", "secret",
                                      check=lambda *args: checked.append(args))
    # 10002 was already in the pool, so the login is checked through the first new port.
    assert checked == [("isp.decodo.com", 10001, "user1", "secret", "socks5")]
    assert result["added"] == 3 and result["skipped"] == 1 and result["requested"] == 4
    added = [p for p in pool() if p.get("source_id") == decodo["id"]]
    assert sorted(p["port"] for p in added) == [10001, 10003, 10004]
    assert {(p["host"], p["username"], p["password"], p["type"]) for p in added} == {
        ("isp.decodo.com", "user1", "secret", "socks5")}


def test_nothing_is_added_when_the_login_is_refused(decodo, pool):
    def refuse(*args):
        raise decodo_service.DecodoError("Decodo refused this username and password.")
    with pytest.raises(decodo_service.DecodoError, match="refused"):
        decodo_service.add_ports(decodo["id"], "isp.decodo.com", 10005, 10006, "user1", "wrong", check=refuse)
    assert len(pool()) == 1


def test_no_login_check_when_every_port_is_already_in_the_pool(decodo):
    result = decodo_service.add_ports(decodo["id"], "isp.decodo.com", 10002, 10002, "user1", "secret",
                                      check=lambda *args: pytest.fail("checked"))
    assert result["added"] == 0 and result["skipped"] == 1


@pytest.mark.parametrize("host,first,last,user,password,message", [
    ("example.com", 10001, 10002, "u", "p", "Decodo endpoint"),
    ("isp.decodo.com", 9000, 10002, "u", "p", "Ports run"),
    ("isp.decodo.com", 10005, 10001, "u", "p", "last port"),
    ("isp.decodo.com", 10001, 10301, "u", "p", "up to 200"),
    ("isp.decodo.com", 10001, 10002, "", "p", "username and password"),
    ("isp.decodo.com", 10001, 10002, "u", "a:b", "colon"),
])
def test_bad_input_is_refused(decodo, host, first, last, user, password, message):
    with pytest.raises(decodo_service.DecodoError, match=message):
        decodo_service.add_ports(decodo["id"], host, first, last, user, password, check=lambda *a: None)


def test_only_decodo_sources_take_ports(pool):
    with pytest.raises(decodo_service.DecodoError, match="isn't a Decodo source"):
        decodo_service.add_ports(proxy_sources.DEFAULT_ID, "isp.decodo.com", 10001, 10001, "u", "p",
                                 check=lambda *a: None)


@pytest.mark.parametrize("returncode,stdout,message", [
    (97, "000", "refused this username"),
    (0, "407", "refused this username"),
    (28, "000", "curl 28"),
    (0, "502", "HTTP 502"),
])
def test_login_check_explains_failures(monkeypatch, returncode, stdout, message):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, returncode, stdout, ""))
    with pytest.raises(decodo_service.DecodoError, match=message):
        decodo_service._check_login("isp.decodo.com", 10001, "u", "p", "socks5")


def test_login_check_keeps_the_password_out_of_the_command_line(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda args, **k: calls.append((args, k)) or
                        subprocess.CompletedProcess(args, 0, "200", ""))
    decodo_service._check_login("isp.decodo.com", 10001, "user1", "s3cret", "socks5")
    args, kwargs = calls[0]
    assert "s3cret" not in " ".join(args) and "s3cret" in kwargs["input"]
    assert "socks5h://isp.decodo.com:10001" in kwargs["input"]
