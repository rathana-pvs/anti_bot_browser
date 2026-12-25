"""Decodo ISP proxies: one static IP per port on a Decodo ISP endpoint.

Decodo's ISP plans give every port on `isp.decodo.com` (10001-63000) its own static IP. All ports
share one proxy user and password, and Decodo's Public API doesn't cover ISP plans, so there is
nothing to sync: a Decodo source gets its proxies from a port range the person enters, one pool
entry per port (`isp.decodo.com:10001`, `:10002`, ...).

The login is checked through the first new port before anything is added, so a wrong password
stops early. Each new entry is then checked like any imported proxy, which records its exit IP.
The pool already flags a proxy whose exit IP changes between checks ("IP changed"); for Decodo
that means Decodo moved the port to another IP.
"""
from __future__ import annotations

import re
import subprocess

from backend.services import proxy_service, proxy_sources

DEFAULT_HOST = "isp.decodo.com"
MIN_PORT = 10001
MAX_PORT = 63000
MAX_PORTS = 200
CHECK_URL = "https://ip.decodo.com/json"
HOST_RE = re.compile(r"^(?:[a-z0-9-]+\.)*decodo\.com$")


class DecodoError(ValueError):
    pass


def _check_login(host: str, port: int, username: str, password: str, protocol: str) -> None:
    """One request through a port, so a wrong login stops before anything is added."""
    network = {"proxy_host": host, "proxy_port": port, "proxy_type": protocol,
               "proxy_user": username, "proxy_pass": password}
    lines = proxy_service._proxy_test_config(network, 20) + [f'url = "{CHECK_URL}"', 'write-out = "%{http_code}"']
    try:
        result = subprocess.run(["curl", "--disable", "--config", "-"], input="\n".join(lines) + "\n",
                                capture_output=True, text=True, timeout=25, check=False,
                                env=proxy_service._curl_environment())
    except subprocess.TimeoutExpired as exc:
        raise DecodoError(f"{host}:{port} didn't answer in time. Try again.") from exc
    except OSError as exc:
        raise DecodoError("The login check couldn't start.") from exc
    status = result.stdout.strip()
    # curl 97: the SOCKS5 proxy refused the login. HTTP proxies answer 407 instead.
    if result.returncode == 97 or status == "407":
        raise DecodoError("Decodo refused this username and password. Copy them from the Decodo dashboard "
                          "(ISP proxies → Proxy setup).")
    if result.returncode:
        raise DecodoError(f"Couldn't connect through {host}:{port} (curl {result.returncode}). Check the port, "
                          "or try again.")
    if status != "200":
        raise DecodoError(f"{host}:{port} answered HTTP {status or 'nothing'}.")


def add_ports(source_id: str, host: str, port_from: int, port_to: int, username: str, password: str,
              check=None) -> dict:
    """Adds one pool proxy per port from `port_from` to `port_to` to the Decodo source.
    Ports already in the pool, in any source, are skipped."""
    if not proxy_sources.exists(source_id):
        raise DecodoError("This proxy source no longer exists.")
    source = proxy_sources.get(source_id)
    if source["provider"] != "decodo":
        raise DecodoError(f"{source['name']} isn't a Decodo source.")
    host = (host or DEFAULT_HOST).strip().lower()
    username = (username or "").strip()
    if not HOST_RE.match(host):
        raise DecodoError(f"Enter a Decodo endpoint, such as {DEFAULT_HOST}.")
    for port in (port_from, port_to):
        if isinstance(port, bool) or not isinstance(port, int) or not MIN_PORT <= port <= MAX_PORT:
            raise DecodoError(f"Ports run from {MIN_PORT} to {MAX_PORT}.")
    if port_to < port_from:
        raise DecodoError("The last port must be the same as or after the first port.")
    if port_to - port_from + 1 > MAX_PORTS:
        raise DecodoError(f"Add up to {MAX_PORTS} ports at a time.")
    if not username or not password:
        raise DecodoError("Enter the proxy username and password from the Decodo dashboard.")
    if any(c in value for value in (username, password) for c in ":\r\n") or max(len(username), len(password)) > 200:
        raise DecodoError("The username and password can't contain a colon or a line break.")

    taken = {(p.get("host"), int(p.get("port") or 0)) for p in proxy_service.load_proxy_pool()}
    ports = [port for port in range(port_from, port_to + 1) if (host, port) not in taken]
    if not ports:
        return {"added": 0, "skipped": port_to - port_from + 1, "total": len(taken), "added_ids": [],
                "requested": port_to - port_from + 1}
    (check or _check_login)(host, ports[0], username, password, source["protocol"])
    lines = "\n".join(f"{host}:{port}:{username}:{password}" for port in ports)
    result = proxy_service.import_proxies_from_text(lines, source_id)
    return {**result, "skipped": result["skipped"] + (port_to - port_from + 1 - len(ports)),
            "requested": port_to - port_from + 1}
