"""Page info in and out of Page Manager, as one CSV file: export writes it, import reads it back.

One row per Page and admin (a Page without admins gets one row with the admin cells blank), so each
admin's UID sits beside its Page with where that identity is now: the account that is it, that
account's device, proxy, state and working Page, its backups and latest restore. The Page's own
cells repeat on each of its rows; its follower history is on its first row only.

ID cells are written as ="…" so a spreadsheet keeps all their digits as text instead of turning
them into 6.15E+13; import reads them either way.

Import adds a Page not known yet and fills a known one: a value in the file replaces the stored
one, a blank cell leaves it alone. Admins are added with their times, never removed. Follower
readings are added to the history. An account the file shows working as the Page gets that working
Page when it is on this computer (same account ID, or the same UID) and has no working Page yet.
Columns that only describe things now (health, state, device, proxy, backups) are ignored on
import: accounts, proxies and backups are never created by it.
"""
from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.modules.page_manager import library, pages
from backend.modules.page_manager.library import PageError

MAX_IMPORT_PAGES = 5000
MAX_IMPORT_ROWS = 100_000
PAGE_FIELDS = ("name", "username", "category", "group_name", "notes")

CSV_COLUMNS = [
    "Page ID", "Page name", "Admin UID", "Admin name", "Admin state", "Admin added by", "Admin first seen",
    "Admin last seen", "Admin removed", "Account", "Account ID", "Account working Page", "Device", "Phone",
    "Android user", "Proxy", "Account hold note", "Backups", "Latest backup", "Latest restore",
    "Page link", "Username", "Category", "Group", "Tags", "Status", "Source", "Followers", "Followers seen",
    "Page health", "Page issues", "Admins", "Live admins", "Notes", "Follower history",
]
ID_COLUMNS = ("Page ID", "Admin UID", "Account working Page")


def _iso(stamp: Any) -> str | None:
    if not isinstance(stamp, (int, float)) or stamp <= 0:
        return None
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="seconds")


def _link(page_id: str) -> str:
    return "" if library.is_local(page_id) else f"https://www.facebook.com/profile.php?id={page_id}"


def _proxy_label(proxy_id: str | None, proxies: dict[str, dict]) -> str | None:
    if not proxy_id:
        return None
    proxy = proxies.get(proxy_id) or {}
    return f"{proxy['host']}:{proxy['port']}" if proxy.get("host") and proxy.get("port") else \
        (proxy.get("host") or proxy_id)


def _account(account: dict | None, proxies: dict[str, dict]) -> dict[str, Any] | None:
    if not account:
        return None
    return {key: account.get(key) for key in (
        "profile_id", "name", "uid", "page_id", "state", "stage", "hold_note", "where", "shows_other_page",
        "proxy_id")} | {"proxy": _proxy_label(account.get("proxy_id"), proxies)}


def _page_record(page: dict[str, Any], proxies: dict[str, dict]) -> dict[str, Any]:
    admins = [{**{key: admin.get(key) for key in (
        "uid", "name", "source", "listed", "first_seen", "last_seen", "removed_at", "state", "backups", "restore")},
        "account": _account(admin.get("account"), proxies)} for admin in page["admins"]]
    return {
        **{key: page.get(key) for key in (
            "page_id", "name", "username", "category", "group_name", "tags", "notes", "status", "source",
            "followers", "followers_seen_at", "created", "updated", "admin_count", "live_admins", "at_risk",
            "health")},
        "link": _link(page["page_id"]),
        "admins": admins,
        "follower_history": library.follower_history(page["page_id"], limit=100_000),
    }


def export_data(page_ids: list[str] | None = None) -> dict[str, Any]:
    """The full export for these Pages (all when None), in the Pages list's order."""
    chosen = None if page_ids is None else set(page_ids)
    proxies = pages._proxies()
    overview = pages.overview()
    records = [_page_record(page, proxies) for page in overview["pages"] if chosen is None or page["page_id"] in chosen]
    return {"pages": records}


def _as_text(value: Any) -> str:
    """An ID a spreadsheet keeps as text, all digits (a local Page ID is text already)."""
    return "" if not value else value if library.is_local(value) else f'="{value}"'


def _csv_rows(data: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for page in data["pages"]:
        base = {
            "Page ID": _as_text(page["page_id"]), "Page name": page["name"], "Page link": page["link"],
            "Username": page.get("username") or "", "Category": page.get("category") or "",
            "Group": page.get("group_name") or "", "Tags": "; ".join(page.get("tags") or []),
            "Status": page["status"], "Source": page.get("source") or "",
            "Followers": "" if page.get("followers") is None else page["followers"],
            "Followers seen": page.get("followers_seen_at") or "", "Page health": page["health"]["level"],
            "Page issues": "; ".join(issue["text"] for issue in page["health"]["issues"]),
            "Admins": page["admin_count"], "Live admins": page["live_admins"], "Notes": page.get("notes") or "",
        }
        history = "; ".join(f"{reading['seen_at']} = {reading['followers']}" for reading in page["follower_history"])
        page_rows = []
        for admin in page["admins"] or [None]:
            if admin is None:
                page_rows.append(dict(base))
                continue
            account = admin.get("account") or {}
            where = account.get("where") or {}
            restore = admin.get("restore") or {}
            backups = admin.get("backups") or {}
            page_rows.append({**base,
                              "Admin UID": _as_text(admin.get("uid")), "Admin name": admin.get("name") or "",
                              "Admin state": "removed" if admin.get("removed_at") else admin.get("state") or "",
                              "Admin added by": admin.get("source") or "",
                              "Admin first seen": _iso(admin.get("first_seen")) or "",
                              "Admin last seen": _iso(admin.get("last_seen")) or "",
                              "Admin removed": _iso(admin.get("removed_at")) or "",
                              "Account": account.get("name") or "", "Account ID": account.get("profile_id") or "",
                              "Account working Page": _as_text(account.get("page_id")),
                              "Device": where.get("label") or "", "Phone": where.get("phone") or "",
                              "Android user": "" if where.get("android_user_id") is None else where["android_user_id"],
                              "Proxy": account.get("proxy") or "", "Account hold note": account.get("hold_note") or "",
                              "Backups": backups.get("count") or 0, "Latest backup": _iso(backups.get("latest")) or "",
                              "Latest restore": f"{restore['state']} {_iso(restore.get('created')) or ''}".strip()
                              if restore else ""})
        page_rows[0]["Follower history"] = history
        rows.extend(page_rows)
    return rows


def to_csv(data: dict[str, Any]) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=CSV_COLUMNS)
    writer.writeheader()
    writer.writerows(_csv_rows(data))
    return out.getvalue()


def _write_new(folder: Path, stem: str, suffix: str, text: str, encoding: str) -> Path:
    for attempt in range(1, 1000):
        target = folder / (f"{stem}{suffix}" if attempt == 1 else f"{stem} ({attempt}){suffix}")
        try:
            with open(target, "x", encoding=encoding, newline="") as handle:
                handle.write(text)
            return target
        except FileExistsError:
            continue
    raise PageError("That folder already has too many Page exports with this name.")


def export_to_folder(folder: Path, page_ids: list[str] | None = None) -> dict[str, Any]:
    """Writes the CSV into `folder`, never over an existing file. With a BOM, so a spreadsheet opens
    non-Latin names correctly."""
    if not folder.is_absolute() or not folder.is_dir():
        raise PageError("Choose a folder that exists on this computer.")
    data = export_data(page_ids)
    stem = f"facebook-pages-{datetime.now().strftime('%Y-%m-%d-%H%M')}"
    path = _write_new(folder, stem, ".csv", to_csv(data), "utf-8-sig")
    return {"path": str(path), "pages": len(data["pages"]),
            "admins": sum(1 for page in data["pages"] for admin in page["admins"] if admin.get("uid"))}


def export_as_text(page_ids: list[str] | None = None) -> dict[str, Any]:
    """The same CSV as `export_to_folder`, returned for a browser to download; `path` is its file name."""
    data = export_data(page_ids)
    return {"path": f"facebook-pages-{datetime.now().strftime('%Y-%m-%d-%H%M')}.csv",
            "csv": "\ufeff" + to_csv(data), "pages": len(data["pages"]),
            "admins": sum(1 for page in data["pages"] for admin in page["admins"] if admin.get("uid"))}


# --- import ---------------------------------------------------------------------------------------

def _text_or_none(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _record_page_id(record: dict[str, Any]) -> str:
    """The Page's ID, or the local ID of a Page whose link was not known when it was exported."""
    text = str(record.get("page_id") or "").strip()
    return text if library.is_local(text) else library.parse_page_id(text)


def _apply_page(page_id: str, record: dict[str, Any]) -> str:
    """Creates or fills the Page; says which: "created", "updated" or "unchanged"."""
    values: dict[str, Any] = {field: _text_or_none(record.get(field)) for field in PAGE_FIELDS}
    values = {field: value for field, value in values.items() if value is not None}
    if isinstance(record.get("tags"), list) and record["tags"]:
        values["tags"] = record["tags"]
    status = record.get("status")
    if status not in (None, "", library.ACTIVE, library.ARCHIVED):
        raise PageError("Status must be active or archived.")
    existing = library.get_page(page_id)
    if existing is None:
        library.create_page(page_id, values.get("name") or library.PLACEHOLDER_NAME.format(page_id),
                            username=values.get("username"), category=values.get("category"),
                            group_name=values.get("group_name"), notes=values.get("notes", ""),
                            tags=values.get("tags"), source=record.get("source") or library.MANUAL)
        if status == library.ARCHIVED:
            library.update_page(page_id, {"status": status})
        return "created"
    if status:
        values["status"] = status
    changes = {field: value for field, value in values.items() if existing.get(field) != value}
    if changes:
        library.update_page(page_id, changes)
    return "updated" if changes else "unchanged"


def _apply_followers(page_id: str, record: dict[str, Any]) -> int:
    readings = [reading for reading in record.get("follower_history") or [] if isinstance(reading, dict)]
    if isinstance(record.get("followers"), int) and record.get("followers_seen_at"):
        readings.append({"followers": record["followers"], "seen_at": record["followers_seen_at"]})
    before = len(library.follower_history(page_id, limit=100_000))
    for reading in readings:
        if isinstance(reading.get("followers"), int) and isinstance(reading.get("seen_at"), str):
            library.record_seen(page_id, followers=reading["followers"], seen_at=reading["seen_at"],
                                profile_id=reading.get("profile_id") if isinstance(reading.get("profile_id"), str) else None)
    return len(library.follower_history(page_id, limit=100_000)) - before


def _local_accounts() -> tuple[dict[str, dict], dict[str, dict]]:
    active = pages.accounts()
    return {entry["profile_id"]: entry for entry in active}, {entry["uid"]: entry for entry in active if entry["uid"]}


def _link_account(page_id: str, account: dict | None, by_id: dict[str, dict], by_uid: dict[str, dict]) -> bool:
    """Gives the matching local account this working Page when it has none. Only an account the file
    shows working as this Page, matched by its account ID or else its UID."""
    if not isinstance(account, dict) or account.get("page_id") != page_id:
        return False
    local = by_id.get(account.get("profile_id") or "")
    if local is None or (account.get("uid") and local["uid"] and local["uid"] != account["uid"]):
        local = by_uid.get(account.get("uid") or "")
    if local is None or local["page_id"] or local["state"] is None:
        return False
    pages.set_working_page(local["profile_id"], page_id)
    local["page_id"] = page_id
    return True


def _cell(row: dict[str, Any], column: str) -> str:
    """A cell's text, with a spreadsheet's ="…" text wrapper taken off."""
    value = row.get(column)
    text = value.strip() if isinstance(value, str) else ""
    if text.startswith('="') and text.endswith('"'):
        text = text[2:-1].strip()
    return text


def _id_cell(row: dict[str, Any], column: str, line: int) -> str:
    text = _cell(row, column)
    if text and ("E+" in text.upper() or "." in text) and text.replace(".", "").upper().replace("E+", "").isdigit():
        raise PageError(f"{column} {text} on line {line} was shortened by a spreadsheet; its digits are lost.")
    return text


def _stamp(text: str) -> float | None:
    if not text:
        return None
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp()


def _history(text: str) -> list[dict[str, Any]]:
    readings = []
    for part in text.split(";"):
        seen_at, _, count = part.partition("=")
        count = count.strip().replace(",", "")
        if seen_at.strip() and count.isdigit():
            readings.append({"seen_at": seen_at.strip(), "followers": int(count)})
    return readings


def parse_csv(text: str) -> list[dict[str, Any]]:
    """The export's rows grouped back into Pages, in the order they first appear. A Page's details
    come from the first of its rows that has each one."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    reader.fieldnames = [(name or "").strip() for name in reader.fieldnames or []]
    if "Page ID" not in reader.fieldnames and "Page link" not in reader.fieldnames:
        raise PageError("This file has no \"Page ID\" column. Choose a CSV file a Page export wrote.")
    records: dict[str, dict[str, Any]] = {}
    fields = {"name": "Page name", "username": "Username", "category": "Category", "group_name": "Group",
              "notes": "Notes", "status": "Status", "source": "Source"}
    for line, row in enumerate(reader, start=2):
        if line - 1 > MAX_IMPORT_ROWS:
            raise PageError(f"A file can hold at most {MAX_IMPORT_ROWS} rows.")
        if not any(_cell(row, column) for column in reader.fieldnames):
            continue
        try:
            key = _id_cell(row, "Page ID", line) or _cell(row, "Page link")
        except PageError as error:
            key = f"error:{line}"
            records[key] = {"line": line, "error": str(error), "name": _cell(row, "Page name") or None}
            continue
        if not key:
            records[f"error:{line}"] = {"line": line, "error": "The row has no Page ID.", "name": _cell(row, "Page name") or None}
            continue
        record = records.setdefault(key, {"line": line, "page_id": key, "admins": [], "follower_history": []})
        if "error" in record:
            continue
        for field, column in fields.items():
            if not record.get(field) and _cell(row, column):
                record[field] = _cell(row, column)
        if not record.get("tags") and _cell(row, "Tags"):
            record["tags"] = [tag.strip() for tag in _cell(row, "Tags").split(";") if tag.strip()]
        followers = _cell(row, "Followers").replace(",", "")
        if record.get("followers") is None and followers.isdigit() and _cell(row, "Followers seen"):
            record["followers"], record["followers_seen_at"] = int(followers), _cell(row, "Followers seen")
        record["follower_history"] += _history(_cell(row, "Follower history"))
        try:
            uid = _id_cell(row, "Admin UID", line)
            working = _id_cell(row, "Account working Page", line)
        except PageError as error:
            record["error"] = str(error)
            continue
        if uid:
            record["admins"].append({
                "uid": uid, "source": _cell(row, "Admin added by") or library.MANUAL,
                "first_seen": _stamp(_cell(row, "Admin first seen")), "last_seen": _stamp(_cell(row, "Admin last seen")),
                "removed_at": _stamp(_cell(row, "Admin removed")),
                "account": {"profile_id": _cell(row, "Account ID") or None, "uid": uid, "page_id": working or None}})
    return list(records.values())


def import_csv(text: str) -> dict[str, Any]:
    """Adds and fills Pages from a Page export's CSV. Pages are taken one by one: one that can't be
    used is reported with its first line and the rest still go in."""
    return _import_records(parse_csv(text))


def _import_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    data = {"pages": records}
    if len(data["pages"]) > MAX_IMPORT_PAGES:
        raise PageError(f"A file can hold at most {MAX_IMPORT_PAGES} Pages.")
    result: dict[str, Any] = {"created": 0, "updated": 0, "unchanged": 0, "admins_added": 0,
                              "followers_added": 0, "accounts_linked": 0, "skipped": []}
    by_id, by_uid = _local_accounts()
    seen: set[str] = set()
    for index, record in enumerate(data["pages"], start=1):
        page_id = None
        try:
            if record.get("error"):
                raise PageError(record["error"])
            page_id = _record_page_id(record)
            if page_id in seen:
                raise PageError("This Page is already earlier in the file.")
            seen.add(page_id)
            outcome = _apply_page(page_id, record)
            admins_added = 0
            for admin in record.get("admins") or []:
                if not isinstance(admin, dict) or not admin.get("uid"):
                    continue
                if library.import_admin(page_id, str(admin["uid"]), source=admin.get("source") or library.MANUAL,
                                        first_seen=admin.get("first_seen"), last_seen=admin.get("last_seen"),
                                        removed_at=admin.get("removed_at")):
                    admins_added += 1
            for admin in record.get("admins") or []:
                if isinstance(admin, dict) and not admin.get("removed_at") and \
                        _link_account(page_id, admin.get("account"), by_id, by_uid):
                    result["accounts_linked"] += 1
            followers_added = _apply_followers(page_id, record)
            result["admins_added"] += admins_added
            result["followers_added"] += followers_added
            if outcome == "unchanged" and (admins_added or followers_added):
                outcome = "updated"
            result[outcome] += 1
        except PageError as error:
            name = record.get("name")
            result["skipped"].append({"line": record.get("line", index), "page_id": page_id, "name": name,
                                      "error": str(error)})
    return result
