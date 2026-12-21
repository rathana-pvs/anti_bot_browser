"""Export Library accounts: a `|`-separated text file, or a ZIP in the import format.

Both are written only into a folder the person chose on this computer (or, for text, handed back to
the page to save). They hold passwords and 2FA secrets in plain text, so nothing here is logged.

Text: one account per line, the columns the person picked in their order, joined with `|`. The
importer splits on `|` with no escaping, so a `|`, tab or line break inside a value becomes a space
and is counted. The default columns, name|uid|password|2fa, import again unchanged.

ZIP: `accounts.json` (name, uid, password, 2fa, the saved extra fields as extra_1..n, and the
Library's own keys: folder, notes, attention, confirmed_email) and one `<UID>.tgz` per account from
its Latest backup. The importer reads it back as it was; builds that do not know the Library keys
keep them as extra fields.
"""
from __future__ import annotations

import json
import time
import zipfile
from pathlib import Path
from typing import Any, Callable

from backend.modules.phone_manager import identity_import, library

# Column id -> label. Location, attention and backup date come from the Library listing.
TEXT_COLUMNS = {
    "name": "Name", "uid": "UID", "password": "Password", "2fa": "2FA secret", "extra": "Extra saved fields",
    "email": "Confirmed email", "notes": "Note", "folder": "Folder", "location": "Location",
    "attention": "Attention", "backup_date": "Backup date",
}
DEFAULT_COLUMNS = ("name", "uid", "password", "2fa")
MAX_ACCOUNTS = 20000
_COPY_CHUNK = 4 * 1024 * 1024


class ExportError(ValueError):
    pass


def _clean(value: Any) -> tuple[str, bool]:
    """The value as one `|`-separated field, and whether anything had to be replaced."""
    text = "" if value is None else str(value)
    cleaned = text.replace("\r\n", " ").translate({ord("|"): " ", ord("\n"): " ", ord("\r"): " ", ord("\t"): " "})
    return cleaned, cleaned != text


def _attention_text(row: dict[str, Any]) -> str:
    attention = row.get("attention") or {}
    parts = []
    if attention.get("system"):
        parts.append(attention["system"]["reason"])
    if attention.get("last"):
        parts.append(f"Last account: {attention['last']['reason']}")
    if attention.get("manual"):
        parts.append(attention["manual"].get("note") or library.ATTENTION_MARKED)
    return "; ".join(parts)


def _unique(folder: Path, stem: str, suffix: str) -> Path:
    target, count = folder / f"{stem}{suffix}", 1
    while target.exists():
        count += 1
        target = folder / f"{stem} ({count}){suffix}"
    return target


def _stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def _credentials(uids: list[str]) -> dict[str, dict[str, Any]]:
    found = {}
    for uid in uids:
        saved = library.credentials(uid)
        if saved:
            found[uid] = saved
    return found


def text_lines(rows: list[dict[str, Any]], columns: list[str], *, header: bool,
               folder_names: dict[str, str]) -> tuple[list[str], int]:
    """The export's lines, and how many values had a `|` or line break replaced."""
    unknown = [column for column in columns if column not in TEXT_COLUMNS]
    if not columns or unknown or len(set(columns)) != len(columns):
        raise ExportError("Choose the columns to export, each once.")
    if not 1 <= len(rows) <= MAX_ACCOUNTS:
        raise ExportError(f"Choose between 1 and {MAX_ACCOUNTS:,} accounts to export.")
    saved = _credentials([row["uid"] for row in rows])
    lines, replaced = [], 0
    if header:
        lines.append("|".join(TEXT_COLUMNS[column] for column in columns))
    for row in rows:
        login = saved.get(row["uid"], {})
        backup = row.get("backup") or {}
        values: list[Any] = []
        for column in columns:
            if column == "extra":
                values.extend(login.get("extra") or [])
                continue
            values.append({
                "name": row.get("name"), "uid": row["uid"], "password": login.get("password"), "2fa": login.get("secret"),
                "email": row.get("email"), "notes": row.get("notes"),
                "folder": folder_names.get(row.get("folder_id") or "", ""),
                "location": "On device" if row.get("location") == "on_device" else "Unused",
                "attention": _attention_text(row),
                "backup_date": time.strftime("%Y-%m-%d %H:%M", time.localtime(backup["created"])) if backup.get("created") else "",
            }[column])
        fields = []
        for value in values:
            cleaned, changed = _clean(value)
            fields.append(cleaned)
            replaced += changed
        lines.append("|".join(fields))
    return lines, replaced


def write_text(folder: Path, lines: list[str]) -> Path:
    library.check_export_folder(folder)
    target = _unique(folder, f"accounts-{_stamp()}", ".txt")
    with target.open("x", encoding="utf-8", newline="\n") as handle:
        target.chmod(0o600)
        handle.write("\n".join(lines) + "\n")
    return target


def accounts_json(rows: list[dict[str, Any]], folder_names: dict[str, str]) -> list[dict[str, str]]:
    saved = _credentials([row["uid"] for row in rows])
    accounts = []
    for row in rows:
        login = saved.get(row["uid"], {})
        entry = {"name": row.get("name") or "", "uid": row["uid"], "password": login.get("password") or "",
                 "2fa": login.get("secret") or ""}
        for index, value in enumerate(login.get("extra") or [], 1):
            entry[f"extra_{index}"] = str(value)
        manual = (row.get("attention") or {}).get("manual")
        own = {"folder": folder_names.get(row.get("folder_id") or "", ""), "notes": row.get("notes") or "",
               "attention": (manual.get("note") or library.ATTENTION_MARKED) if manual else "",
               "confirmed_email": row.get("email") or ""}
        entry.update({key: value for key, value in own.items() if value})
        accounts.append(entry)
    return accounts


def check_zip(rows: list[dict[str, Any]], folder_names: dict[str, str]) -> tuple[bytes, list[dict[str, Any]]]:
    """accounts.json as bytes and the backups to pack; refuses what the importer would refuse."""
    if not 1 <= len(rows) <= MAX_ACCOUNTS:
        raise ExportError(f"Choose between 1 and {MAX_ACCOUNTS:,} accounts to export.")
    payload = json.dumps(accounts_json(rows, folder_names), ensure_ascii=False, indent=1).encode("utf-8")
    if len(payload) > identity_import.MAX_TEXT_BYTES:
        raise ExportError("The account list is larger than an import takes (2 MiB). Export fewer accounts at once.")
    backups = [row["backup"] for row in rows if row.get("backup")]
    too_big = sum(1 for backup in backups if backup.get("size", 0) > identity_import.MAX_BACKUP_BYTES)
    if too_big:
        raise ExportError(f"{too_big} of these backups are larger than an import takes (128 MiB each).")
    if len(backups) > identity_import.MAX_BACKUPS:
        raise ExportError(f"A ZIP can hold at most {identity_import.MAX_BACKUPS:,} backups. Export fewer accounts at once.")
    return payload, backups


def write_zip(folder: Path, rows: list[dict[str, Any]], payload: bytes,
              progress: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    """Writes the ZIP next to its final name and renames it when complete, so the folder never holds
    a half-written export. Returns {path, accounts, backups, missing: [uid]}."""
    library.check_export_folder(folder)
    report = progress or (lambda _state: None)
    packed = []
    missing = []
    for row in rows:
        backup = row.get("backup")
        if not backup:
            continue
        source = library.archive_path(backup)
        if source.is_file():
            packed.append((row["uid"], source, source.stat().st_size))
        else:
            missing.append(row["uid"])
    state = {"done": 0, "total": len(packed), "current": None, "bytes_done": 0,
             "bytes_total": sum(size for _, _, size in packed)}
    report(dict(state))
    target = _unique(folder, f"accounts-{_stamp()}", ".zip")
    partial = target.with_name(target.name + ".part")
    try:
        with zipfile.ZipFile(partial, "x", allowZip64=True) as bundle:
            partial.chmod(0o600)
            bundle.writestr(identity_import.ACCOUNTS_JSON, payload, compress_type=zipfile.ZIP_DEFLATED)
            for uid, source, _size in packed:
                state["current"] = f"{uid}.tgz"
                report(dict(state))
                # Backups are gzip already: stored as they are.
                with source.open("rb") as reader, bundle.open(f"{uid}.tgz", "w", force_zip64=True) as writer:
                    while chunk := reader.read(_COPY_CHUNK):
                        writer.write(chunk)
                        state["bytes_done"] += len(chunk)
                        report(dict(state))
                state["done"] += 1
        partial.replace(target)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    state["current"] = None
    report(dict(state))
    return {"path": str(target), "accounts": len(rows), "backups": len(packed), "missing": missing}
