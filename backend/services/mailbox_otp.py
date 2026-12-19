"""Facebook confirmation codes read from a mailbox over IMAP (Yandex by default), with an app password.

One mailbox serves many accounts through plus addresses: ``name+tag@yandex.com`` is delivered to
``name@yandex.com``, and the ``To:`` header still names the tag, so each code is matched to the account
it was sent for. Only mail that arrived after the request counts, so an old code is never reused.

Mail is opened read-only (nothing is marked read or moved). Standard library only: the phone runner
imports this too.
"""

from __future__ import annotations

import email
import imaplib
import re
import time
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.utils import getaddresses, parsedate_to_datetime
from typing import Callable

DEFAULT_HOST = "imap.yandex.com"
PORT = 993
FOLDERS = ("INBOX", "Spam")
SENDER = "facebookmail.com"
TIMEOUT_S = 30
SUBJECT_CODE = re.compile(r"(?<!\d)(\d{5,8})(?!\d)")
BODY_CODE = re.compile(r"(?:code|код|FB-)\D{0,40}?(\d{5,8})(?!\d)", re.I)
ADDRESS = re.compile(r"[a-z0-9._%+-]{1,64}@[a-z0-9.-]+\.[a-z]{2,24}")


class MailboxError(Exception):
    """The mailbox could not be reached or refused the login."""


def plus_address(base: str, tag: str) -> str:
    """``name@yandex.com`` + ``Profile_012`` -> ``name+profile012@yandex.com``."""
    local, at, domain = base.strip().lower().partition("@")
    clean = re.sub(r"[^a-z0-9]", "", tag.lower())
    if not at or not local or not domain or not clean:
        raise ValueError("A mailbox address and an account tag are both needed.")
    local = local.split("+", 1)[0]
    return f"{local}+{clean}@{domain}"


def _header(msg, name: str) -> str:
    try:
        return str(make_header(decode_header(msg.get(name, ""))))
    except Exception:
        return str(msg.get(name, ""))


def _body(msg) -> str:
    parts = []
    for part in msg.walk():
        if part.get_content_maintype() == "text":
            payload = part.get_payload(decode=True)
            if payload:
                parts.append(payload.decode(part.get_content_charset() or "utf-8", "replace"))
    return re.sub(r"<[^>]+>", " ", "\n".join(parts))


def code_of(subject: str, body: str) -> str | None:
    """The code in "063643 is your code to confirm this email", else the number after "code" in the body.
    A string, so a leading 0 is kept."""
    if "code" in subject.lower() or "код" in subject.lower():
        found = SUBJECT_CODE.search(subject)
        if found:
            return found.group(1)
    found = BODY_CODE.search(body)
    return found.group(1) if found else None


def recipients(msg) -> set[str]:
    found: set[str] = set()
    for name in ("To", "Cc", "Delivered-To", "X-Original-To"):
        value = _header(msg, name)
        if value:  # one header at a time: an empty one makes Python's strict parser drop them all
            found.update(address.lower() for _, address in getaddresses([value]) if address)
    return found


def sent_at(msg) -> datetime | None:
    try:
        value = parsedate_to_datetime(msg.get("Date", ""))
    except (TypeError, ValueError):
        return None
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def code_for(msg, to: str, after: datetime) -> str | None:
    """The message's code when it is Facebook's, for `to`, and sent at or after `after` (one minute
    of clock difference allowed); None otherwise."""
    sender = " ".join(address for _, address in getaddresses([_header(msg, "From")])).lower()
    if SENDER not in sender:
        return None
    if to.lower() not in recipients(msg):
        return None
    when = sent_at(msg)
    if when is None or when < after - timedelta(minutes=1):
        return None
    return code_of(_header(msg, "Subject"), _body(msg))


class Mailbox:
    def __init__(self, address: str, app_password: str, host: str = DEFAULT_HOST):
        self.address, self.password, self.host = address, app_password, host or DEFAULT_HOST
        self.imap: imaplib.IMAP4_SSL | None = None
        self._checked: set[tuple[str, bytes]] = set()  # messages already read that held no code for us

    def __enter__(self) -> "Mailbox":
        self.connect()
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def connect(self) -> None:
        try:
            self.imap = imaplib.IMAP4_SSL(self.host, PORT, timeout=TIMEOUT_S)
            self.imap.login(self.address, self.password)
        except imaplib.IMAP4.error as error:
            self.imap = None
            raise MailboxError(
                f"The mailbox refused the login ({error}). In Yandex Mail, turn on IMAP and 'App passwords and "
                "OAuth tokens' under Settings > Mail clients, and use an app password made for Mail.") from None
        except OSError as error:
            self.imap = None
            raise MailboxError(f"Could not reach {self.host}: {error}") from None

    def close(self) -> None:
        if self.imap is not None:
            try:
                self.imap.logout()
            except Exception:
                pass
            self.imap = None

    def _search(self, folder: str, to: str, since: datetime) -> list[bytes]:
        assert self.imap is not None
        status, _ = self.imap.select(f'"{folder}"', readonly=True)
        if status != "OK":
            return []
        # The recipient is checked on each message, not in the search: a server may not match a plus
        # address in TO. SINCE is a whole day, so the day before is searched too (time zones).
        day = (since - timedelta(days=1)).strftime("%d-%b-%Y")
        status, data = self.imap.uid("SEARCH", None, "FROM", f'"{SENDER}"', "SINCE", day)
        return data[0].split() if status == "OK" and data and data[0] else []

    def find_code(self, to: str, after: datetime) -> str | None:
        """The newest matching code in Inbox or Spam right now, or None."""
        if self.imap is None:
            self.connect()
        assert self.imap is not None
        best: tuple[datetime, str] | None = None
        for folder in FOLDERS:
            for uid in self._search(folder, to, after)[-20:]:
                if (folder, uid) in self._checked:
                    continue
                status, data = self.imap.uid("FETCH", uid, "(BODY.PEEK[])")
                if status != "OK" or not data or not isinstance(data[0], tuple):
                    continue
                msg = email.message_from_bytes(data[0][1])
                code = code_for(msg, to, after)
                when = sent_at(msg)
                if not code:
                    self._checked.add((folder, uid))
                elif when and (best is None or when > best[0]):
                    best = (when, code)
        return best[1] if best else None

    def wait_for_code(self, to: str, after: datetime, timeout: float = 180, every: float = 6,
                      should_stop: Callable[[], bool] = lambda: False) -> str | None:
        """Looks every `every` seconds until a code for `to` arrives or `timeout` passes. One connection
        for the whole wait; reconnects once if Yandex drops it."""
        deadline = time.monotonic() + timeout
        reconnects = 0
        while time.monotonic() < deadline and not should_stop():
            try:
                code = self.find_code(to, after)
            except (imaplib.IMAP4.abort, OSError):
                if reconnects >= 2:
                    raise
                reconnects += 1
                self.close()
                time.sleep(every)
                continue
            if code:
                return code
            time.sleep(every)
        return None


def check(address: str, app_password: str, host: str = DEFAULT_HOST) -> dict:
    """Logs in once and counts Facebook mail in the inbox: whether the settings work."""
    with Mailbox(address, app_password, host) as box:
        assert box.imap is not None
        box.imap.select('"INBOX"', readonly=True)
        status, data = box.imap.uid("SEARCH", None, "FROM", f'"{SENDER}"')
        count = len(data[0].split()) if status == "OK" and data and data[0] else 0
    return {"ok": True, "facebook_mails": count}
