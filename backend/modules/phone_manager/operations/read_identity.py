"""Reads which Facebook identity an Android user holds, from the app's own preference files.

Ported from Hybrid's `scan_account_work`. Facebook's files are readable only as root, so ADB runs
as root for the read and is switched back afterwards. Following the ADB root rule, the phone is
held by its maintenance reservation, and only the user being read is started (with Facebook
stopped) if it was not running; it is stopped again afterwards. Users already running are left as
they are. Nothing is written and Facebook is never opened.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from backend.modules.phone_manager import identities
from backend.modules.phone_manager.operations.capture import (
    PACKAGE, CaptureFailed, Progress, _running_users, _unlocked, rooted, write_result,
)
from backend.services.adb_client import AdbClient, AdbError


class ReadFailed(CaptureFailed):
    """A reason the read stopped, written for the person who asked."""


def read_identity(client: AdbClient, serial: str, user_id: int, progress: Progress, *,
                  expected_user_serial: int | None = None) -> dict[str, Any]:
    if not isinstance(user_id, int) or user_id < 1:
        raise ReadFailed("Choose a secondary Android user.")
    progress("checking", "Checking the phone")
    users = {user.user_id for user in client.users(serial)}
    if user_id not in users:
        raise ReadFailed(f"User {user_id} no longer exists on the phone.")
    user_serial = client.user_serials(serial).get(user_id)
    if expected_user_serial is not None and user_serial != expected_user_serial:
        raise ReadFailed(f"User {user_id} was removed and created again since the phone was scanned. Scan the phone first.")
    if not client.package_installed(serial, user_id, PACKAGE):
        return {"user_id": user_id, "user_serial": user_serial, "uid": None, "name": None, "facebook_installed": False,
                "warnings": []}
    warnings: list[str] = []
    started = False
    with rooted(client, serial, warnings) as root:
        try:
            if user_id not in _running_users(client, serial):
                progress("starting", f"Starting user {user_id} with Facebook stopped")
                client.start_user(serial, user_id)
                client.shell(serial, "am", "force-stop", "--user", str(user_id), PACKAGE)
                started = True
            if not _unlocked(client, serial, user_id):
                raise ReadFailed("Unlock this user on the phone once, then try again.")
            progress("reading", "Reading Facebook's account files")
            try:
                found = identities.identity_from(identities.phone_reader(root, serial, user_id))
            except identities.IdentityUnreadable as exc:
                raise ReadFailed(str(exc)) from exc
        finally:
            if started:
                try:
                    client.stop_user(serial, user_id)
                except AdbError as exc:
                    warnings.append(f"User {user_id} could not be stopped again: {exc}")
    return {"user_id": user_id, "user_serial": user_serial, **found, "facebook_installed": True, "warnings": warnings}


def run_worker(argv: list[str] | None = None, client: AdbClient | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phone Manager identity read worker")
    parser.add_argument("--serial", required=True)
    parser.add_argument("--user", type=int, required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--user-serial", type=int)
    args = parser.parse_args(argv)
    out_dir = Path(args.out)

    def progress(stage: str, message: str) -> None:
        try:
            print(json.dumps({"event": "progress", "stage": stage, "message": message}), flush=True)
        except (OSError, ValueError):
            try:
                sys.stdout = open(os.devnull, "w")
            except OSError:
                pass

    try:
        found = read_identity(client or AdbClient(), args.serial, args.user, progress,
                              expected_user_serial=args.user_serial)
        write_result(out_dir, {"status": "succeeded", "identity": found})
        return 0
    except CaptureFailed as exc:
        write_result(out_dir, {"status": "failed", "error": str(exc)})
    except AdbError as exc:
        write_result(out_dir, {"status": "failed", "error": f"The phone stopped answering: {exc}"})
    except Exception as exc:  # noqa: BLE001 — the reason is reported, never swallowed
        write_result(out_dir, {"status": "failed", "error": f"Unexpected error: {type(exc).__name__}: {exc}"})
    return 1


if __name__ == "__main__":
    sys.exit(run_worker())
