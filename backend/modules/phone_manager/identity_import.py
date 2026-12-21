"""Import an account export ZIP: identities with their credentials, and their Facebook backups.

The format is Hybrid's (`import_zip`): the account list, plus `.gz`/`.tgz` Facebook backups in the
restore archive format. The account list is `accounts.json` when the ZIP has it (a list of
{name, uid, password, 2fa, email, passmail, cookie, ...} objects), and then any TXT is skipped;
otherwise exactly one UTF-8 TXT of `name|UID|password|2FA secret` lines. Fields after the 2FA
secret are kept privately. `device_info/*` archives of a full export are skipped. A backup belongs
to an account when exactly one UID from the list appears as a digit run in its file name.

Everything is checked and every backup copied into private staging before anything is filed, and
filing is one transaction. Credentials go only into the library's identities table: never into
job records, results, logs or error messages (errors name a TXT line number, never its values).
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import stat
import threading
import uuid
import zipfile
import zlib
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO

from backend.core.jobs import maintenance_jobs
from backend.modules.phone_manager import library
from backend.modules.phone_manager.operations import restore as restore_op

OPERATION = "import_identities"
MAX_UPLOAD_BYTES = 8 * 1024**3
MIN_FREE_BYTES = 2 * 1024**3
MAX_DIRECTORY_BYTES = 4 * 1024**2
MAX_TEXT_BYTES = 2 * 1024**2
MAX_ENTRIES = 4096
MAX_BACKUPS = 1000
MAX_BACKUP_BYTES = 128 * 1024**2
MAX_FIELDS = 32
MAX_FIELD_CHARS = 1024
MAX_EXTRA_FIELD_CHARS = 16384  # extra fields include full cookie strings
CHUNK = 1024**2
MANIFEST = "manifest.json"
ACCOUNTS_JSON = "accounts.json"
JSON_FIELDS = ("name", "uid", "password", "2fa")  # then the other keys, in file order
# Keys the Library's own ZIP export adds to each account (docs/PHONE_LIBRARY_PLAN.md). They describe
# the identity in the Library rather than its login, so they are not kept as extra fields. Builds
# that do not know them keep them as extra fields instead, so the ZIP still imports there.
LIBRARY_KEYS = ("folder", "notes", "attention", "confirmed_email")
BACKUP_SUFFIXES = (".gz", ".tgz")

upload_lock = threading.Lock()


class InvalidExport(ValueError):
    pass


class _ZipReader:
    """Give ZipFile a seekable stream without allowing it to load a huge central directory."""

    def __init__(self, source: BinaryIO):
        self.source = source
        self.size = source.seek(0, 2)

    def seek(self, offset: int, whence: int = 0) -> int:
        return self.source.seek(offset, whence)

    def tell(self) -> int:
        return self.source.tell()

    def seekable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            size = self.size - self.tell()
        if size > MAX_DIRECTORY_BYTES:
            raise InvalidExport("The ZIP directory or account list is too large.")
        return self.source.read(size)


def _check_members(members: list[zipfile.ZipInfo]) -> tuple[zipfile.ZipInfo, list[zipfile.ZipInfo], int]:
    """The account list (accounts.json, else the one TXT), the backups, and how many export files
    are skipped. Refuses anything else."""
    if not 1 <= len(members) <= MAX_ENTRIES:
        raise InvalidExport(f"Choose a ZIP with between 1 and {MAX_ENTRIES:,} entries.")
    names: set[PurePosixPath] = set()
    texts, lists, backups, skipped = [], [], [], 0
    for member in members:
        name = member.orig_filename
        path = PurePosixPath(name)
        mode = stat.S_IFMT(member.external_attr >> 16)
        directory = member.is_dir()
        if (not path.parts or path.is_absolute() or ".." in path.parts or "\\" in name or ":" in name
                or any(ord(char) < 32 for char in name) or path in names or member.flag_bits & 1
                or mode not in (0, stat.S_IFDIR if directory else stat.S_IFREG)):
            raise InvalidExport("The ZIP contains an unsafe, duplicate, or encrypted entry.")
        names.add(path)
        if directory:
            continue
        lower = name.lower()
        if path.name.lower() == ACCOUNTS_JSON:
            lists.append(member)
        elif path.parts[0] == "device_info" and lower.endswith(BACKUP_SUFFIXES):
            skipped += 1  # a full export's device identity: not Facebook app data
        elif lower.endswith(".txt"):
            texts.append(member)
        elif lower.endswith(BACKUP_SUFFIXES):
            backups.append(member)
        else:
            raise InvalidExport("The ZIP may hold only accounts.json or one account TXT, Facebook backups "
                                "(.gz or .tgz), and a full export's device_info/ archives.")
    if len(lists) > 1:
        raise InvalidExport("Include at most one accounts.json in the ZIP.")
    if lists:
        account_list, skipped = lists[0], skipped + len(texts)  # the JSON is exact: the TXT copy is not read
    elif len(texts) == 1:
        account_list = texts[0]
    else:
        raise InvalidExport("Include accounts.json or exactly one account TXT file in the ZIP.")
    if len(backups) > MAX_BACKUPS:
        raise InvalidExport(f"Include at most {MAX_BACKUPS:,} backups in one ZIP.")
    for member in [account_list, *backups]:
        if member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise InvalidExport("The ZIP must use standard compression (stored or deflated).")
    for member in backups:
        if not 1 <= member.file_size <= MAX_BACKUP_BYTES or member.compress_size > MAX_BACKUP_BYTES + 65536:
            raise InvalidExport(f"Each backup must be between 1 byte and 128 MiB: {member.orig_filename}.")
    return account_list, backups, skipped


def _read_text(bundle: zipfile.ZipFile, entry: zipfile.ZipInfo) -> str:
    label = "accounts.json" if PurePosixPath(entry.orig_filename).name.lower() == ACCOUNTS_JSON else "The account TXT"
    if not 1 <= entry.file_size <= MAX_TEXT_BYTES or entry.compress_size > MAX_TEXT_BYTES + 8192:
        raise InvalidExport(f"{label} must be at most 2 MiB.")
    with bundle.open(entry) as content:
        raw = content.read(MAX_TEXT_BYTES + 1)
    if len(raw) != entry.file_size:
        raise InvalidExport(f"{label} is incomplete or too large.")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeError as exc:
        raise InvalidExport(f"{label} must use UTF-8.") from exc


def parse_accounts_json(text: str, library_fields: dict[str, dict[str, str]] | None = None) -> dict[str, list[str]]:
    """UID -> [name, UID, password, 2FA secret, extra...] from accounts.json. Only the UID is required.
    The Library's own keys (LIBRARY_KEYS) go into `library_fields` per UID, not into the extras."""
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise InvalidExport("accounts.json is not valid JSON.") from exc
    if isinstance(data, dict) and isinstance(data.get("accounts"), list):
        data = data["accounts"]
    if not isinstance(data, list):
        raise InvalidExport("accounts.json must be a list of accounts.")
    accounts: dict[str, list[str]] = {}
    for number, item in enumerate(data, 1):
        if not isinstance(item, dict):
            raise InvalidExport(f"Invalid account {number} in accounts.json: it is not an object.")
        values = {str(key).strip().lower(): value for key, value in item.items()}
        if any(not (value is None or isinstance(value, (str, int))) or isinstance(value, bool)
               for value in values.values()):
            raise InvalidExport(f"Invalid account {number} in accounts.json: a field is not text.")
        text_of = {key: "" if value is None else str(value).strip() for key, value in values.items()}
        fields = [text_of.get(key, "") for key in JSON_FIELDS]
        fields += [value for key, value in text_of.items() if key not in JSON_FIELDS and key not in LIBRARY_KEYS]
        own = {key: text_of[key][:MAX_EXTRA_FIELD_CHARS] for key in LIBRARY_KEYS if text_of.get(key)}
        problem = _line_problem(fields)
        if problem:
            problem = problem.replace("(field 1)", "(name)").replace("(field 2)", "(uid)").replace("field ", "value ")
            raise InvalidExport(f"Invalid account {number} in accounts.json: {problem}.")
        if fields[1] in accounts:
            raise InvalidExport(f"Duplicate account ID in accounts.json (account {number}).")
        accounts[fields[1]] = fields
        if own and library_fields is not None:
            library_fields[fields[1]] = own
    if not accounts:
        raise InvalidExport("accounts.json has no accounts.")
    return accounts


def parse_accounts(text: str) -> dict[str, list[str]]:
    """UID -> [name, UID, password, 2FA secret, extra...]. Name, password and secret may be empty."""
    accounts: dict[str, list[str]] = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        # Tabs and stray separators from spreadsheets or copy-paste are spacing, not data.
        fields = [value.replace("\t", " ").strip() for value in line.split("|")]
        problem = _line_problem(fields)
        if problem:
            raise InvalidExport(f"Invalid account TXT line {number}: {problem}. Expected name|UID|password|"
                                "2FA secret, optionally followed by more fields (email, cookies, ...).")
        if fields[1] in accounts:
            raise InvalidExport(f"Duplicate account ID on TXT line {number}.")
        accounts[fields[1]] = fields + [""] * (4 - len(fields))
    if not accounts:
        raise InvalidExport("The account TXT is empty.")
    return accounts


def _line_problem(fields: list[str]) -> str | None:
    """Which rule a TXT line breaks, described without any of its values."""
    if len(fields) < 2:
        return "it has no | separator (a line wrapped onto two, or a note line?)"
    if len(fields) > MAX_FIELDS:
        return f"it has more than {MAX_FIELDS} fields"
    if len(fields[0]) > 200:
        return "the name (field 1) is longer than 200 characters"
    if not re.fullmatch(r"[0-9]{5,30}", fields[1]):
        return "the UID (field 2) is not 5 to 30 digits"
    for index, value in enumerate(fields, 1):
        if len(value) > (MAX_FIELD_CHARS if index <= 4 else MAX_EXTRA_FIELD_CHARS):
            return f"field {index} is too long"
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            return f"field {index} contains a control character"
    return None


def _match_uid(filename: str, accounts: dict[str, list[str]]) -> str | None:
    tokens = set(re.findall(r"(?<!\d)\d{5,30}(?!\d)", PurePosixPath(filename).name))
    matches = tokens.intersection(accounts)
    return next(iter(matches)) if len(matches) == 1 else None


def _copy_backup(bundle: zipfile.ZipFile, member: zipfile.ZipInfo, target: Path) -> tuple[str, int]:
    """Copies one backup out of the ZIP, bounded by its declared size; the ZIP's CRC is checked."""
    digest, copied = hashlib.sha256(), 0
    with bundle.open(member) as source, target.open("xb") as destination:
        target.chmod(0o600)
        while block := source.read(CHUNK):
            copied += len(block)
            if copied > member.file_size:
                raise InvalidExport(f"A backup is larger than the ZIP says: {member.orig_filename}.")
            digest.update(block)
            destination.write(block)
    if copied != member.file_size:
        raise InvalidExport(f"A backup in the ZIP is truncated: {member.orig_filename}.")
    return digest.hexdigest(), copied


def stage_export(source: BinaryIO, staging: Path, job_id: str | None = None,
                 library_fields: dict[str, dict[str, str]] | None = None
                 ) -> tuple[dict[str, list[str]], list[dict[str, Any]], int]:
    """Reads and checks the whole export, copying each backup into `staging`. Files nothing. The
    Library's own keys from accounts.json are put into `library_fields`."""
    try:
        with zipfile.ZipFile(_ZipReader(source)) as bundle:
            text_entry, backups, skipped = _check_members(bundle.infolist())
            text = _read_text(bundle, text_entry)
            is_json = PurePosixPath(text_entry.orig_filename).name.lower() == ACCOUNTS_JSON
            accounts = parse_accounts_json(text, library_fields) if is_json else parse_accounts(text)
            needed = sum(member.file_size for member in backups)
            if needed and shutil.disk_usage(staging).free < needed + MIN_FREE_BYTES:
                raise InvalidExport("Free more disk space before importing this ZIP (2 GiB is kept free).")
            staged = []
            for index, member in enumerate(backups, 1):
                if job_id:
                    maintenance_jobs.progress(job_id, "checking", f"Checking backup {index} of {len(backups)}")
                target = staging / f"{index}.tar.gz"
                digest, size = _copy_backup(bundle, member, target)
                try:
                    restore_op.check_archive(target)
                except restore_op.RestoreFailed as exc:
                    raise InvalidExport(f"{member.orig_filename}: {exc}") from None
                staged.append({"backup_id": uuid.uuid4().hex, "path": target, "sha256": digest, "size": size,
                               "filename": PurePosixPath(member.orig_filename).name[:200],
                               "source_filename": member.orig_filename,
                               "uid": _match_uid(member.orig_filename, accounts)})
    except (zipfile.BadZipFile, NotImplementedError, EOFError, OverflowError, zlib.error) as exc:
        raise InvalidExport("The selected file is not a readable ZIP export, or an entry in it is damaged.") from exc
    return accounts, staged, skipped


def start(source: BinaryIO, module: str, collection: str | None = None, folder_id: str | None = None) -> dict:
    """Start a local job. On success the worker owns the temporary file and upload lock.
    `folder_id` files every imported identity in that Library folder."""
    job = maintenance_jobs.create(module, OPERATION, {}, "Import accounts and backups from ZIP")
    try:
        threading.Thread(target=_run, args=(job["id"], source, collection, folder_id), name="phone-identity-import",
                         daemon=True).start()
    except RuntimeError:
        maintenance_jobs.finish(job["id"], maintenance_jobs.FAILED, error="The ZIP import could not start.")
        raise
    return job


def _run(job_id: str, source: BinaryIO, collection: str | None = None, folder_id: str | None = None) -> None:
    try:
        staging = library.staging_dir(job_id)
        with source:
            maintenance_jobs.update(job_id, started_at=maintenance_jobs.now())
            maintenance_jobs.progress(job_id, "validating", "Reading the account list")
            library_fields: dict[str, dict[str, str]] = {}
            accounts, staged, skipped = stage_export(source, staging, job_id, library_fields)
        # Written before any file enters the library, so a restart can remove what was not recorded.
        (staging / MANIFEST).write_text(json.dumps([item["backup_id"] for item in staged]), encoding="utf-8")
        maintenance_jobs.progress(job_id, "saving", "Saving accounts and backups")
        result = library.import_export(job_id, accounts, staged, collection=collection, skipped=skipped,
                                       folder_id=folder_id, library_fields=library_fields)
    except (InvalidExport, library.ImportConflict, library.FolderError) as exc:
        maintenance_jobs.finish(job_id, maintenance_jobs.FAILED, error=str(exc))
    except Exception:
        maintenance_jobs.finish(job_id, maintenance_jobs.FAILED, error="The ZIP import could not be completed.")
    else:
        maintenance_jobs.finish(job_id, maintenance_jobs.SUCCEEDED, result=result)
    finally:
        try:
            library.discard_staging(job_id)
        finally:
            upload_lock.release()


def _discard_unfiled(job_id: str) -> None:
    try:
        ids = json.loads((library.LIBRARY_DIR / "staging" / job_id / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        ids = []
    if isinstance(ids, list):
        library.discard_unfiled([value for value in ids if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value)])
    library.discard_staging(job_id)


def reconcile(job_id: str) -> None:
    """Recover the committed result, or mark the import interrupted after a restart. Filing is one
    transaction, so an import is either fully filed or not at all; leftover files are removed."""
    try:
        result = library.identity_import_result(job_id)
        if result is None:
            _discard_unfiled(job_id)
        else:
            library.discard_staging(job_id)
    except (OSError, sqlite3.Error):
        maintenance_jobs.finish(job_id, maintenance_jobs.INTERRUPTED,
                                error="The import result could not be verified. Check the Library before retrying.")
        return
    if result is not None:
        maintenance_jobs.finish(job_id, maintenance_jobs.SUCCEEDED, result=result)
    else:
        maintenance_jobs.finish(job_id, maintenance_jobs.INTERRUPTED,
                                error="The ZIP import was interrupted before anything was saved. Choose the ZIP again.")
