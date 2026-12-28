"""A proxy's address as a phone needs it.

The phone's companion app takes its SOCKS5 upstream only as an IP address: its VPN carries all of
the user's traffic, DNS included, so it cannot look the proxy's name up itself. Some providers give
a host name (Decodo: isp.decodo.com), so the PC looks it up and sends the IPv4 address instead. The
pool keeps the host name; a phone reporting the IP is matched back to that entry (`same_host`).
"""
from __future__ import annotations

import ipaddress
import socket
import time

_TTL_S = 60.0
_cache: dict[str, tuple[float, list[str]]] = {}


def is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(str(host).strip())
        return True
    except ValueError:
        return False


def _lookup(host: str) -> list[str]:
    now = time.monotonic()
    cached = _cache.get(host)
    if cached and now - cached[0] < _TTL_S:
        return cached[1]
    try:
        infos = socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        infos = []
    addresses = list(dict.fromkeys(info[4][0] for info in infos))
    if addresses:
        _cache[host] = (now, addresses)
    return addresses


def phone_host(host: str) -> str:
    """The IPv4 address to give a phone for this proxy host."""
    host = str(host or "").strip()
    if is_ip(host):
        return host
    addresses = _lookup(host)
    if not addresses:
        raise ValueError(f"This PC couldn't look up the IP address of {host}. Check the internet connection, then try again.")
    return addresses[0]


def same_host(pool_host: str, phone_host_value: str) -> bool:
    """Whether a phone's proxy host is this pool entry's host, or the address its name looks up to."""
    pool_host, phone_host_value = str(pool_host or "").strip(), str(phone_host_value or "").strip()
    if pool_host == phone_host_value:
        return True
    if not pool_host or is_ip(pool_host) or not is_ip(phone_host_value):
        return False
    return phone_host_value in _lookup(pool_host)
