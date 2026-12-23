"""Bandwidth used through Webshare proxies, read from each Webshare source's own API.

Two views, both read-only at Webshare:

- Source usage: bytes used in the current billing period against the plan's limit, from Webshare's
  hourly stats. Cached for a few minutes per source; Refresh reads it again.
- Proxy usage: bytes per proxy IP, which only Webshare's activity log has (one row per request).
  A background tick reads whole closed hours of it, sums them per IP into `proxy_usage_hourly`, and
  throws the request rows away. Each hour is summed again from scratch and overwrites its rows, so a
  retry or an overlap never counts twice. The cursor (`proxy_usage_cursor`) is the end of the last
  hour summed; each run goes back one hour before it, to pick up requests Webshare logged late.

Usage is kept for 90 days, as long as Webshare keeps activity. Proxies are keyed by IP, so a proxy
replaced at Webshare keeps its history under its old IP. Webshare leaves the IP out of activity for
residential plans; those requests count only in the source usage.

The API key is used only with proxy.webshare.io (webshare_service._request).
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone

from backend.db.runtime import bound
from backend.services import proxy_sources, webshare_service
from backend.services.webshare_service import WebshareError

logger = logging.getLogger(__name__)

GB = 1_000_000_000  # Webshare's plan limit is in GB; decimal, like its dashboard.
SOURCE_CACHE_SECONDS = 600
MIN_REFRESH_SECONDS = 30
RETENTION_DAYS = 90
FIRST_SYNC_DAYS = 6          # Webshare's own default window for activity.
HOURS_PER_RUN = 48           # A first sync of 6 days catches up over a few runs.
LATE_MINUTES = 15            # An hour is read once it has been closed this long.
PAGE_SIZE = 100
MAX_PAGES_PER_HOUR = 400     # 40,000 requests; beyond that the hour is kept as partial.
PAGES_PER_RUN = 1500         # Then the run stops after that hour and the next one carries on.
SYNC_INTERVAL_MINUTES = 15

_cache_lock = threading.Lock()
_cache: dict[str, tuple[float, dict]] = {}
_sync_lock = threading.Lock()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _hour(moment: datetime) -> datetime:
    return moment.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)


def webshare_sources() -> list[dict]:
    """Webshare sources with a saved key: the ones that can report usage."""
    return [s for s in proxy_sources.list_public() if s["provider"] == "webshare" and s["key_set"]]


# --- Source usage (billing period) --------------------------------------------------------------

def source_usage(source_id: str, refresh: bool = False, now=_now) -> dict:
    """This billing period's bandwidth for one Webshare source, against its plan's limit."""
    with _cache_lock:
        cached = _cache.get(source_id)
    age = time.monotonic() - cached[0] if cached else None
    if cached and (age < MIN_REFRESH_SECONDS or (not refresh and age < SOURCE_CACHE_SECONDS)):
        return {**cached[1], "proxy_sync": sync_state(source_id)}
    _, key = webshare_service._webshare_source(source_id)
    usage = _read_source_usage(key, now())
    usage["source_id"] = source_id
    with _cache_lock:
        _cache[source_id] = (time.monotonic(), usage)
    return {**usage, "proxy_sync": sync_state(source_id)}


def forget(source_id: str) -> None:
    """Drops the cached usage, such as when the source's key changes."""
    with _cache_lock:
        _cache.pop(source_id, None)


def _read_source_usage(key: str, now: datetime) -> dict:
    request = webshare_service._request
    subscription = request("GET", "/v2/subscription/", key)
    start, end = _parse(subscription.get("start_date")), _parse(subscription.get("end_date"))
    if not start or not end:
        raise WebshareError("Webshare didn't say when this billing period starts and ends.")
    limit_gb = None
    if subscription.get("plan") is not None:
        plan = request("GET", f"/v2/subscription/plan/{subscription['plan']}/", key)
        limit_gb = plan.get("bandwidth_limit")
    until = min(now, end)
    rows = request("GET", "/v2/stats/", key,
                   params={"timestamp__gte": _iso(start), "timestamp__lte": _iso(until)}) if until > start else []
    hourly = [{"t": r["timestamp"], "bytes": int(r.get("bandwidth_total") or 0),
               "requests": int(r.get("requests_total") or 0), "failed": int(r.get("requests_failed") or 0)}
              for r in (rows if isinstance(rows, list) else []) if r.get("timestamp") and not r.get("is_projected")]
    used = sum(h["bytes"] for h in hourly)
    elapsed = (until - start).total_seconds()
    period = (end - start).total_seconds()
    # At this period's pace so far; not shown until a few hours have passed.
    projected = round(used * period / elapsed) if elapsed >= 6 * 3600 else None
    return {
        "used_bytes": used,
        "limit_bytes": round(float(limit_gb) * GB) if limit_gb else None,
        "projected_bytes": projected,
        "requests": sum(h["requests"] for h in hourly),
        "failed": sum(h["failed"] for h in hourly),
        "period_start": _iso(start), "period_end": _iso(end),
        "throttled": bool(subscription.get("throttled")),
        "hourly": hourly,
        "updated_at": _iso(now),
    }


# --- Proxy usage (activity log, per IP) -------------------------------------------------------

def sync_state(source_id: str) -> dict | None:
    database = bound()
    if database is None:
        return None
    with database.read() as db:
        row = db.execute("SELECT synced_until,last_error,updated_at FROM proxy_usage_cursor WHERE source_id=?",
                         (source_id,)).fetchone()
    return {"synced_until": row["synced_until"], "last_error": row["last_error"]} if row else None


def _sum_hour(key: str, start: datetime) -> tuple[dict[str, list[int]], bool, int]:
    """{ip: [bytes, requests, failed]} for one closed hour of activity, whether it was cut short, and pages read."""
    totals: dict[str, list[int]] = {}
    params = {"timestamp__gte": _iso(start), "timestamp__lte": _iso(start + timedelta(hours=1) - timedelta(seconds=1)),
              "page": 1, "page_size": PAGE_SIZE}
    path: str | None = "/v2/proxy/activity/"
    for page in range(1, MAX_PAGES_PER_HOUR + 1):
        data = webshare_service._request("GET", path, key, params=params) if params else \
            webshare_service._request("GET", path, key)
        for row in data.get("results") or []:
            address = row.get("proxy_address")
            if not address:
                continue
            item = totals.setdefault(address, [0, 0, 0])
            item[0] += int(row.get("bytes") or 0)
            item[1] += 1
            item[2] += 1 if row.get("error_reason") else 0
        path, params = data.get("next"), None
        if not path:
            return totals, False, page
    return totals, True, MAX_PAGES_PER_HOUR


def _save_hour(database, source_id: str, hour: datetime, totals: dict, partial: bool) -> None:
    stamp = _iso(hour)
    with database.transaction() as db:
        db.execute("DELETE FROM proxy_usage_hourly WHERE source_id=? AND hour=?", (source_id, stamp))
        db.executemany("INSERT INTO proxy_usage_hourly(source_id,address,hour,bytes,requests,failed,partial) "
                       "VALUES(?,?,?,?,?,?,?)",
                       [(source_id, address, stamp, b, r, f, int(partial)) for address, (b, r, f) in totals.items()])


def _save_cursor(database, source_id: str, synced_until: str, error: str | None) -> None:
    with database.transaction() as db:
        db.execute("""INSERT INTO proxy_usage_cursor(source_id,synced_until,last_error,updated_at) VALUES(?,?,?,?)
                      ON CONFLICT(source_id) DO UPDATE SET synced_until=excluded.synced_until,
                        last_error=excluded.last_error,updated_at=excluded.updated_at""",
                   (source_id, synced_until, error, time.time()))


def sync_source(source_id: str, now=_now) -> dict:
    """Sums the closed hours of activity this source hasn't summed yet, oldest first."""
    database = bound()
    if database is None:
        return {"hours": 0}
    _, key = webshare_service._webshare_source(source_id)
    current = now()
    last_closed = _hour(current - timedelta(minutes=LATE_MINUTES))  # end of the newest hour to read
    state = sync_state(source_id)
    synced = _parse(state["synced_until"]) if state else None
    start = (synced - timedelta(hours=1)) if synced else _hour(current - timedelta(days=FIRST_SYNC_DAYS))
    start = max(start, _hour(current - timedelta(days=RETENTION_DAYS - 1)))
    hours, pages, hour = 0, 0, start
    try:
        while hour < last_closed and hours < HOURS_PER_RUN and pages < PAGES_PER_RUN:
            totals, partial, read = _sum_hour(key, hour)
            pages += read
            if partial:
                logger.warning("proxy_usage_hour_partial", extra={"event": "proxy_usage_hour_partial",
                                                                  "source_id": source_id, "hour": _iso(hour)})
            _save_hour(database, source_id, hour, totals, partial)
            hour += timedelta(hours=1)
            hours += 1
            # The cursor only moves forward; the overlap hour leaves it where it was.
            if not synced or hour > synced:
                synced = hour
                _save_cursor(database, source_id, _iso(hour), None)
    except WebshareError as exc:
        _save_cursor(database, source_id, _iso(synced or start), str(exc))
        raise
    if hours == 0 and state and state.get("last_error"):
        _save_cursor(database, source_id, state["synced_until"], None)
    return {"hours": hours, "synced_until": _iso(synced) if synced else None}


def prune(now=_now) -> None:
    database = bound()
    if database is None:
        return
    before = _iso(_hour(now() - timedelta(days=RETENTION_DAYS)))
    keep = {s["id"] for s in webshare_sources()}
    with database.transaction() as db:
        db.execute("DELETE FROM proxy_usage_hourly WHERE hour<?", (before,))
        # A deleted source, or one without its key now, starts over if it comes back.
        gone = [r["source_id"] for r in db.execute("SELECT source_id FROM proxy_usage_cursor")
                if r["source_id"] not in keep]
        db.executemany("DELETE FROM proxy_usage_cursor WHERE source_id=?", [(g,) for g in gone])


def sync_tick() -> None:
    """Scheduled: reads new activity for every Webshare source with a key, one source at a time."""
    if not _sync_lock.acquire(blocking=False):
        return
    try:
        for source in webshare_sources():
            try:
                sync_source(source["id"])
            except WebshareError as exc:
                logger.warning("proxy_usage_sync_failed", extra={"event": "proxy_usage_sync_failed",
                                                                 "source_id": source["id"], "error": str(exc)})
            except Exception:
                logger.exception("proxy_usage_sync_crashed")
        prune()
    finally:
        _sync_lock.release()


def sync_soon() -> bool:
    """Starts a sync in the background unless one is running."""
    if _sync_lock.locked():
        return False
    threading.Thread(target=sync_tick, name="proxy-usage-sync", daemon=True).start()
    return True


def proxy_usage(days: int, now=_now) -> dict:
    """Bytes, requests and failed requests per proxy IP over the last `days` days."""
    database = bound()
    since = _iso(_hour(now() - timedelta(days=days)))
    if database is None:
        return {"days": days, "since": since, "by_address": {}, "synced": {}}
    with database.read() as db:
        rows = db.execute("""SELECT address, SUM(bytes) AS bytes, SUM(requests) AS requests, SUM(failed) AS failed,
                                    MAX(partial) AS partial
                             FROM proxy_usage_hourly WHERE hour>=? GROUP BY address""", (since,)).fetchall()
        cursors = db.execute("SELECT source_id,synced_until,last_error FROM proxy_usage_cursor").fetchall()
    return {"days": days, "since": since,
            "by_address": {r["address"]: {"bytes": r["bytes"], "requests": r["requests"], "failed": r["failed"],
                                          "partial": bool(r["partial"])} for r in rows},
            "synced": {r["source_id"]: {"synced_until": r["synced_until"], "last_error": r["last_error"]}
                       for r in cursors}}
