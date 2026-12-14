"""Import an account export ZIP: identities with their credentials, and their Facebook backups.

The format is Hybrid's (`import_zip`): exactly one UTF-8 TXT of `name|UID|password|2FA secret`
lines (more fields are kept privately), plus `.gz`/`.tgz` Facebook backups in the restore archive
format. `accounts.json` and `device_info/*` archives of a full export are skipped. A backup belongs
to an account when exactly one UID from the TXT appears as a digit run in its file name.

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
CHUNK = 1024**2
MANIFEST = "manifest.json"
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
    """The account TXT, the backups, and how many export files are skipped. Refuses anything else."""
    if not 1 <= len(members) <= MAX_ENTRIES:
        raise InvalidExport(f"Choose a ZIP with between 1 and {MAX_ENTRIES:,} entries.")
    names: set[PurePosixPath] = set()
    texts, backups, skipped = [], [], 0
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
        if name == "accounts.json" or (path.parts[0] == "device_info" and lower.endswith(BACKUP_SUFFIXES)):
            skipped += 1  # a full export's device identity and metadata: not Facebook app data
        elif lower.endswith(".txt"):
            texts.append(member)
        elif lower.endswith(BACKUP_SUFFIXES):
            backups.append(member)
        else:
            raise InvalidExport("The ZIP may hold only one account TXT, Facebook backups (.gz or .tgz), "
                                "and a full export's accounts.json and device_info/ archives.")
    if len(texts) != 1:
        raise InvalidExport("Include exactly one account TXT file in the ZIP.")
    if len(backups) > MAX_BACKUPS:
        raise InvalidExport(f"Include at most {MAX_BACKUPS:,} backups in one ZIP.")
    for member in [texts[0], *backups]:
        if member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise InvalidExport("The ZIP must use standard compression (stored or deflated).")
    for member in backups:
        if not 1 <= member.file_size <= MAX_BACKUP_BYTES or member.compress_size > MAX_BACKUP_BYTES + 65536:
            raise InvalidExport(f"Each backup must be between 1 byte and 128 MiB: {member.orig_filename}.")
    return texts[0], backups, skipped


def _read_text(bundle: zipfile.ZipFile, entry: zipfile.ZipInfo) -> str:
    if not 1 <= entry.file_size <= MAX_TEXT_BYTES or entry.compress_size > MAX_TEXT_BYTES + 8192:
        raise InvalidExport("The account TXT must be at most 2 MiB.")
    with bundle.open(entry) as content:
        raw = content.read(MAX_TEXT_BYTES + 1)
    if len(raw) != entry.file_size:
        raise InvalidExport("The account TXT is incomplete or too large.")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeError as exc:
        raise InvalidExport("The account TXT must use UTF-8.") from exc


def parse_accounts(text: str) -> dict[str, list[str]]:
    """UID -> [name, UID, password, 2FA secret, extra...]. Password and secret may be missing."""
    accounts: dict[str, list[str]] = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        fields = [value.strip() for value in line.split("|")]
        if (not 2 <= len(fields) <= MAX_FIELDS or not fields[0] or len(fields[0]) > 200
                or not re.fullmatch(r"[0-9]{5,30}", fields[1])
                or any(len(value) > MAX_FIELD_CHARS for value in fields)
                or any(ord(char) < 32 or ord(char) == 127 for value in fields for char in value)):
            raise InvalidExport(f"Invalid account TXT line {number}. Expected name|UID|password|2FA secret, "
                                "optionally followed by more fields.")
        if fields[1] in accounts:
            raise InvalidExport(f"Duplicate account ID on TXT line {number}.")
        accounts[fields[1]] = fields + [""] * (4 - len(fields))
    if not accounts:
        raise InvalidExport("The account TXT is empty.")
    return accounts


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


def stage_export(source: BinaryIO, staging: Path, job_id: str | None = None
                 ) -> tuple[dict[str, list[str]], list[dict[str, Any]], int]:
    """Reads and checks the whole export, copying each backup into `staging`. Files nothing."""
    try:
        with zipfile.ZipFile(_ZipReader(source)) as bundle:
            text_entry, backups, skipped = _check_members(bundle.infolist())
            accounts = parse_accounts(_read_text(bundle, text_entry))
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


def start(source: BinaryIO, module: str, collection: str | None = None) -> dict:
    """Start a local job. On success the worker owns the temporary file and upload lock."""
    job = maintenance_jobs.create(module, OPERATION, {}, "Import accounts and backups from ZIP")
    try:
        threading.Thread(target=_run, args=(job["id"], source, collection), name="phone-identity-import",
                         daemon=True).start()
    except RuntimeError:
        maintenance_jobs.finish(job["id"], maintenance_jobs.FAILED, error="The ZIP import could not start.")
        raise
    return job


def _run(job_id: str, source: BinaryIO, collection: str | None = None) -> None:
    try:
        staging = library.staging_dir(job_id)
        with source:
            maintenance_jobs.update(job_id, started_at=maintenance_jobs.now())
            maintenance_jobs.progress(job_id, "validating", "Reading the account list")
            accounts, staged, skipped = stage_export(source, staging, job_id)
        # Written before any file enters the library, so a restart can remove what was not recorded.
        (staging / MANIFEST).write_text(json.dumps([item["backup_id"] for item in staged]), encoding="utf-8")
        maintenance_jobs.progress(job_id, "saving", "Saving accounts and backups")
        result = library.import_export(job_id, accounts, staged, collection=collection, skipped=skipped)
    except (InvalidExport, library.ImportConflict) as exc:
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
                                error="The import result could not be verified. Check the Identities list before retrying.")
        return
    if result is not None:
        maintenance_jobs.finish(job_id, maintenance_jobs.SUCCEEDED, result=result)
    else:
        maintenance_jobs.finish(job_id, maintenance_jobs.INTERRUPTED,
                                error="The ZIP import was interrupted before anything was saved. Choose the ZIP again.")
