"""Phone job runner: one post, reel or first comment on one phone account (an Android user), or setup's
first-use pass.

Prints one JSON line per event, then the result as the last line, like ``runner.py``. The caller holds
the account and phone locks and has checked the account's network before starting it.

  phone_runner.py --serial S --user 11 --task photo|reel --media FILE [--caption TEXT] [--comment TEXT]
  phone_runner.py --serial S --user 11 --task comment --kind photo|reel [--caption TEXT] --comment TEXT
                  [--published-ago SECONDS | --posted-ago SECONDS]
  phone_runner.py --serial S --user 11 --task recheck --kind reel [--caption TEXT] --published-ago SECONDS
                  [--media-uri URI]   (an unconfirmed reel: Facebook restarted, looked for; nothing sent)
  phone_runner.py --serial S --user 11 --task get_ready     (setup: Facebook's first screens, no post)
  phone_runner.py --serial S --user 11 --task home_icon     (Facebook's icon put on the home screen)
  phone_runner.py --serial S --user 11 --task warming --profile ID --warming-options JSON
  phone_runner.py --serial S --user 11 --task page_info --plan FILE   (fill the Page's empty About fields)
  phone_runner.py --serial S --user 11 --task add_email --plan FILE   (add and confirm a new email)
  phone_runner.py --serial S --user 11 --task create_page --plan FILE (create a Page, switch into it)
  phone_runner.py --serial S --user 11 --task switch_page        (switch from the profile into its first Page)
  phone_runner.py --serial S --user 11 --task check_followers    (read the Page's followers once, no browsing)
"""

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

AUTOMATION = Path(__file__).resolve().parent
sys.path.insert(0, str(AUTOMATION))
sys.path.insert(1, str(AUTOMATION.parent))  # backend.services: adb, scrcpy and the companion app

# Below the backend's priority, before any import starts a thread (see process_priority).
from engine.process_priority import lower_own_priority  # noqa: E402

lower_own_priority()

from engine.resource_signal import read_signal, read_yield  # noqa: E402
from engine.runtime_paths import runtime_root  # noqa: E402
from phone.device import PhoneDevice  # noqa: E402
from phone.flows import PostItem  # noqa: E402
from phone.job import run_comment, run_followers_check, run_get_ready, run_home_icon, run_post, run_recheck, run_warming  # noqa: E402
from phone.email_update import run_email_update  # noqa: E402
from phone.page_create import run_page_create  # noqa: E402
from phone.page_info import run_page_info  # noqa: E402
from phone.page_switch import run_page_switch  # noqa: E402
from warming_options import normalize_warming_options  # noqa: E402


def emit(**event) -> None:
    event["t"] = time.strftime("%H:%M:%S")
    print(json.dumps(event, ensure_ascii=False), flush=True)


async def main(args) -> dict:
    evidence = Path(args.evidence_dir or runtime_root() / "data" / "phone_evidence" / time.strftime("%Y%m%d_%H%M%S"))
    device = PhoneDevice(args.serial, args.user, evidence, emit)
    await device.open()
    try:
        if args.task == "get_ready":
            return await run_get_ready(device, emit)
        if args.task == "home_icon":
            return await run_home_icon(device, emit)
        if args.task == "page_info":
            return await run_page_info(device, json.loads(Path(args.plan).read_text(encoding="utf-8")), emit,
                                       dry_run=args.dry_run)
        if args.task == "add_email":
            return await run_email_update(device, json.loads(Path(args.plan).read_text(encoding="utf-8")), emit,
                                          dry_run=args.dry_run)
        if args.task == "create_page":
            return await run_page_create(device, json.loads(Path(args.plan).read_text(encoding="utf-8")), emit,
                                         dry_run=args.dry_run)
        if args.task == "switch_page":
            return await run_page_switch(device, emit)
        if args.task == "check_followers":
            return await run_followers_check(device, emit)
        if args.task == "warming":
            started = time.time()
            return await run_warming(device, normalize_warming_options(json.loads(args.warming_options)), emit,
                                     lambda: bool(read_yield(args.profile, started) or read_signal()["hold"]))
        if args.task == "recheck":
            return await run_recheck(device, PostItem(args.kind, args.caption), emit, tapped_ago=args.published_ago,
                                     media_uri=args.media_uri)
        if args.task == "comment":
            item = PostItem(args.kind, args.caption, args.comment)
            return await run_comment(device, item, emit, published_ago=args.published_ago,
                                     posted_ago=args.posted_ago)
        item = PostItem(args.task, args.caption, args.comment or "")
        return await run_post(device, item, args.media, emit, comment_now=not args.comment_later)
    finally:
        await device.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Phone job runner")
    parser.add_argument("--serial", required=True)
    parser.add_argument("--user", type=int, required=True, help="Android user of the account")
    parser.add_argument("--task", required=True, choices=["photo", "reel", "comment", "recheck", "get_ready", "home_icon", "warming", "page_info", "add_email", "create_page", "switch_page", "check_followers"])
    parser.add_argument("--kind", choices=["photo", "reel"], default="photo", help="comment task: the post's kind")
    parser.add_argument("--media")
    parser.add_argument("--caption", default="")
    parser.add_argument("--comment", default="")
    parser.add_argument("--published-ago", type=float, help="comment and recheck tasks: seconds since the publish tap")
    parser.add_argument("--posted-ago", type=float,
                        help="comment task, a retry: seconds since the publish tap; looks now for a post no older")
    parser.add_argument("--media-uri", help="recheck task: the reel's video left on the phone, removed once it is found")
    parser.add_argument("--comment-later", action="store_true", help="leave the first comment pending")
    parser.add_argument("--profile", default="", help="warming task: the account, to notice a request to stop")
    parser.add_argument("--warming-options", default="{}", help="warming task: JSON options")
    parser.add_argument("--plan", help="page_info task: JSON file of the values to fill; add_email task: the email, mailbox and password; create_page task: the Page name and category")
    parser.add_argument("--dry-run", action="store_true", help="page_info, add_email and create_page tasks: every screen up to Save, Send or Create, nothing saved")
    parser.add_argument("--evidence-dir")
    options = parser.parse_args()
    if options.task in ("page_info", "add_email", "create_page") and not (options.plan and os.path.isfile(options.plan)):
        parser.error(f"--plan must be an existing file for the {options.task} task")
    if options.task in ("photo", "reel") and not (options.media and os.path.isfile(options.media)):
        parser.error("--media must be an existing file for photo and reel tasks")
    if options.task == "recheck" and options.published_ago is None:
        parser.error("--published-ago is required for the recheck task")
    if options.task == "comment" and not options.comment:
        parser.error("--comment is required for the comment task")
    try:
        outcome = asyncio.run(main(options))
    except Exception as error:  # run_post reports its own errors, so this is the connection itself
        outcome = {"status": "failed", "stage": "connect", "reason": f"{type(error).__name__}: {error}"[:400]}
    print(json.dumps(outcome, ensure_ascii=False), flush=True)
    sys.exit(0 if outcome.get("status") in ("published", "completed") else 1)
