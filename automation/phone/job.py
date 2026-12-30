"""One phone job, start to finish: media in, post or reel, confirmation, first comment, cleanup.

Outcomes:
- ``published``: confirmed on the phone; a reel by its upload bar coming and going, else seen on the
  account's profile. ``comment`` says what
  happened to the first comment.
- ``failed``: stopped before the publish tap; the job may be retried.
- ``uncertain``: the publish tap happened but the post was not confirmed. Never published again
  automatically; the account's profile is checked first.
- ``blocked``: logged out or stopped by Facebook; the account needs review.
"""

from __future__ import annotations

import asyncio
import os
import random
import uuid
from typing import Callable

from backend.services.adb_client import AdbError

from phone.device import KEY_HOME, PhoneError, media_mime
from phone.media_fix import is_fragmented_mp4, remux_to_plain_mp4
from phone.flows import (comment_looks, AccountBlocked, CommentUncertain, Flows, PostItem, ProcessingStuck,
                         PublishUncertain, REEL_PROCESSING_RETRIES, StepFailed, blocked_fields)


EXTENSION = {"image/jpeg": ".jpg", "image/png": ".png", "video/mp4": ".mp4"}


def _media_name(path: str) -> str:
    return f"job_{uuid.uuid4().hex[:12]}{EXTENSION[media_mime(path)]}"


async def _put_media(flows: Flows, path: str) -> str:
    name = _media_name(path)
    playable = await _playable_copy(flows, path) if name.endswith(".mp4") else None
    try:
        return await asyncio.to_thread(flows.device.put_media, playable or path, name)
    except (PhoneError, AdbError) as error:
        raise StepFailed(f"media: {error}") from error
    finally:
        if playable:
            os.unlink(playable)


async def _playable_copy(flows: Flows, path: str) -> str | None:
    """A plain-MP4 copy of a fragmented MP4, which the gallery would list as 00:00 and Facebook's
    picker would refuse to open; None when the file is fine as it is."""
    if not await asyncio.to_thread(is_fragmented_mp4, path):
        return None
    try:
        copy = await asyncio.to_thread(remux_to_plain_mp4, path)
    except Exception as error:  # PyAV raises its own errors for a broken file
        raise StepFailed(f"media: the video is a fragmented MP4 the phone's gallery cannot read, and "
                         f"converting it failed ({error}); re-export it as a normal MP4") from error
    flows.log(event="media", action="remuxed fragmented MP4 to a plain MP4")
    return copy


class PersonalProfile(Exception):
    """Facebook acts as the person, not a Page: posts go out only as a Page, so the job is skipped."""


async def acting_as(flows: Flows) -> str | None:
    """"page", "profile", or None when the ☰ menu could not tell; the menu is closed again."""
    from phone.page_switch import PageSwitcher  # it builds on Flows
    kind, _ = await PageSwitcher(flows).acting_as("post_check")
    return kind


async def _require_page(flows: Flows) -> None:
    """Faraknimela Corputty, December 2026: on the personal profile, a reel went to the plain post composer and
    failed there. Only a menu that reads as the person's skips the post; one that could not tell lets it go on."""
    kind = await acting_as(flows)
    flows.log(event="identity", acting_as=kind)
    if kind == "profile":
        raise PersonalProfile("Facebook is on the personal profile, not a Page, so nothing was posted.")


async def run_post(device, item: PostItem, media_path: str, log: Callable[..., None], *,
                   comment_now: bool = True,
                   before_publish: Callable[[], None] = lambda: None) -> dict:
    """Posts `item` with the media at `media_path`. With `comment_now` the first comment follows
    right away (the phone stays held through the three looks); otherwise it is left "pending" for a
    follow-up `run_comment` once the phone is free."""
    flows = Flows(device, log)
    result: dict = {"status": "failed", "kind": item.kind, "stage": "media", "comment": "not_requested"}
    media_uri, tapped = None, None
    begun = device.now()
    try:
        media_uri = await _put_media(flows, media_path)
        result["stage"] = "open"
        await flows.open_feed()
        result["stage"] = "warm"
        await flows.warm(scrolls=3)
        result["stage"] = "identity"
        await _require_page(flows)
        result["stage"] = "compose"
        for retry in range(REEL_PROCESSING_RETRIES + 1):
            try:
                await flows.start_post(item)
                break
            except ProcessingStuck as stuck:
                if retry == REEL_PROCESSING_RETRIES:
                    raise
                # Facebook was restarted before anything was posted: the reel is made again, and the Page
                # checked again first, as a restart could leave Facebook on another identity.
                result["processing_restarts"] = retry + 1
                log(event="retry", step="compose", attempt=retry + 2, reason=str(stuck)[:200])
                result["stage"] = "identity"
                await flows.discard_until_feed()
                await _require_page(flows)
                result["stage"] = "compose"
        result["stage"] = "publish"
        tapped = await flows.publish(before_publish)
        result["stage"] = "confirm"
        try:
            result["publish_seconds"] = round(await flows.wait_published(item, tapped))
            if item.kind == "reel" and not flows.upload_seen:
                # Without the upload bar seen and gone, nothing showed the upload finished: the profile tells.
                result["stage"] = "confirm_profile"
                result["confirm_looks"] = await flows.confirm_on_profile(item, tapped)
        finally:
            if flows.upload_retries:
                result["upload_retries"] = flows.upload_retries
            if flows.upload_restarts:
                result["upload_restarts"] = flows.upload_restarts
            # Facebook may still send the reel on a later start: an unconfirmed post gets an upload recheck.
            if flows.upload_pending or flows.upload_restarts:
                result["upload_pending"] = True
        # After a tap on Facebook's Try again the reel's upload began then: the comment's looks go from there.
        tapped = max(tapped, flows.upload_from)
        result["status"] = "published"
        log(event="published", kind=item.kind, seconds=result["publish_seconds"])
        if item.comment:
            result["comment"] = "pending"
            if comment_now:
                result["stage"] = "comment"
                result.update(await _comment_after_publish(flows, item, tapped))
    except AccountBlocked as blocked:
        # After the publish tap the post may exist even though the account is now stopped.
        result.update(status="uncertain" if tapped else "blocked", reason=str(blocked), **blocked_fields(blocked))
    except PublishUncertain as unconfirmed:
        result.update(status="uncertain", reason=str(unconfirmed))
    except PersonalProfile as personal:  # raised before anything is composed, so never after the tap
        result.update(status="skipped_personal_profile", reason=str(personal))
    except Exception as failure:  # a dropped stream counts too: after the tap it is never "failed"
        result.update(status="uncertain" if tapped else "failed", reason=f"{type(failure).__name__}: {failure}"[:400])
    finally:
        if result["status"] == "published" and result["comment"] in ("not_requested", "pending", "posted"):
            await _after_success(flows)
        result["seconds"] = round(device.now() - begun)
        log(event=result["status"], stage=result["stage"], reason=result.get("reason"))
        await _clean_up(flows, result, media_uri)
    return result


# A retried comment's post may be dated by the publish tap or by when its upload finished: any post since
# the tap, plus this slack. An older post's time label is older than that, so it ends the look.
RETRY_AGE_SLACK_MINUTES = 15


async def run_comment(device, item: PostItem, log: Callable[..., None], *, published_ago: float | None = None,
                      posted_ago: float | None = None) -> dict:
    """The first comment of an already published post: a follow-up job. `published_ago` is the time
    since the publish was confirmed: the looks keep their timing, and looks already missed become one
    look now. `posted_ago` (a person's Retry, which may come hours later) is the time since the publish
    tap: a few looks now for a post no older than that. With neither, the post is looked for at any age,
    which takes the newest post that shows a time label."""
    flows = Flows(device, log)
    result: dict = {"status": "published", "kind": item.kind, "stage": "comment"}
    try:
        if posted_ago is not None:
            allowed = posted_ago / 60 + RETRY_AGE_SLACK_MINUTES
            result.update(await _comment(flows, item, device.now(), waits=(0, 25, 25), max_age_minutes=allowed))
        elif published_ago is None:
            result.update(await _comment(flows, item, device.now(), waits=(0, 25, 25), max_age_minutes=10 ** 6))
        else:
            result.update(await _comment(flows, item, device.now() - published_ago,
                                         waits=comment_looks(item.kind, published_ago)))
    except AccountBlocked as blocked:
        result.update(comment="blocked", reason=str(blocked), **blocked_fields(blocked))
    finally:
        if result.get("comment") == "posted":
            await _after_success(flows)
        await _home(flows)
    return result


# An upload recheck watches a resumed upload this long, and looks for the reel on the profile at these times.
RECHECK_UPLOAD_LIMIT_S = 300
RECHECK_LOOKS = (0, 45, 60)
# A reel may be dated by the publish tap or by when its upload finished: any post since the tap, plus this slack.
RECHECK_AGE_SLACK_MINUTES = 15


async def run_recheck(device, item: PostItem, log: Callable[..., None], *, tapped_ago: float,
                      media_uri: str | None = None) -> dict:
    """An unconfirmed reel whose upload Facebook may still hold: Facebook is started afresh, which resumes
    a pending upload, the bar is watched until it goes, and the reel is looked for on the profile. Nothing
    is composed or sent: no Try again, no discard, no post. `tapped_ago` is the time since the publish tap.

    ``recheck`` says what was found: ``found`` (status ``published``), ``not_found``, ``still_uploading`` or
    ``upload_error`` (status ``uncertain``)."""
    flows = Flows(device, log)
    flows.allow_upload_retry = False
    flows.reel_upload_limit = RECHECK_UPLOAD_LIMIT_S
    flows.max_upload_restarts = 0  # the restart below is the recheck's one
    result: dict = {"status": "uncertain", "kind": item.kind, "stage": "restart", "recheck": "not_found"}
    try:
        try:
            activity = await asyncio.to_thread(device.restart_facebook)
            log(event="recheck", action="restarted facebook", activity=activity)
        except PhoneError as refused:  # Facebook's icon may still open it
            log(event="recheck", action="restart failed", reason=str(refused)[:200])
            await flows._launch_facebook()
        await device.settle(quiet=1.0, timeout=8.0)
        result["stage"] = "upload"
        started = device.now()
        try:
            await flows.wait_published(item, started)
        except PublishUncertain as unfinished:
            if flows.upload_pending or flows.upload_error_seen:
                result.update(recheck="still_uploading" if flows.upload_pending else "upload_error",
                              reason=str(unfinished))
                return result
            # Neither a bar nor the feed came up in time: the profile still tells.
            log(event="recheck", note="no upload bar seen", reason=str(unfinished)[:200])
        result["stage"] = "profile"
        allowed = (tapped_ago + device.now() - started) / 60 + RECHECK_AGE_SLACK_MINUTES
        try:
            result["confirm_looks"] = await flows._look_for_post(item, device.now(), RECHECK_LOOKS, allowed, "confirm")
        except PublishUncertain as unfinished:  # an upload error on the feed: Try again stays with the person
            result.update(recheck="upload_error", reason=str(unfinished))
            return result
        except StepFailed as unseen:
            result.update(recheck="not_found", reason=str(unseen)[:400])
            return result
        result.update(status="published", recheck="found")
        log(event="published", kind=item.kind, via="recheck")
        if media_uri:
            try:
                await asyncio.to_thread(device.delete_media, media_uri)
            except (PhoneError, AdbError) as error:
                result["media_left"] = media_uri
                log(event="media_not_removed", reason=str(error)[:200])
    except AccountBlocked as blocked:
        result.update(reason=str(blocked), **blocked_fields(blocked))
    except Exception as failure:  # the recheck sends nothing, so any failure leaves the post as it was
        result.update(reason=f"{type(failure).__name__}: {failure}"[:400])
    finally:
        log(event="recheck_done", recheck=result["recheck"], stage=result["stage"], reason=result.get("reason"))
        await _home(flows)
    return result


async def run_get_ready(device, log: Callable[..., None]) -> dict:
    """Setup's first-use pass: Facebook's first screens answered, nothing posted. Taps only."""
    flows = Flows(device, log)
    try:
        await flows.get_ready()
        result = {"status": "ready"}
    except AccountBlocked as blocked:
        result = {"status": "blocked", "reason": str(blocked), **blocked_fields(blocked)}
    except Exception as failure:
        result = {"status": "failed", "reason": f"{type(failure).__name__}: {failure}"[:400]}
    await _home(flows)
    return result


async def run_home_icon(device, log: Callable[..., None]) -> dict:
    """Facebook's icon put on the home screen of an account set up before setup did this. Taps only."""
    flows = Flows(device, log)
    try:
        added = await flows.pin_to_home_screen()
        result = {"status": "completed"} if added else {"status": "failed", "reason": "the icon could not be added"}
    except Exception as failure:
        result = {"status": "failed", "reason": f"{type(failure).__name__}: {failure}"[:400]}
    await _home(flows)
    return result


async def run_warming(device, options: dict, log: Callable[..., None],
                      should_stop: Callable[[], bool] = lambda: False) -> dict:
    """A standalone warming session: `completed`, `failed`, or `blocked` when the account needs review.
    Nothing is published, so a stopped session is never uncertain."""
    flows = Flows(device, log)
    result: dict = {"status": "failed", "stage": "open"}
    try:
        await flows.open_feed()
        result["stage"] = "browse"
        result.update(await flows.visit(options, should_stop), status="completed")
    except AccountBlocked as blocked:
        result.update(status="blocked", reason=str(blocked), **blocked_fields(blocked))
    except Exception as failure:
        result.update(reason=f"{type(failure).__name__}: {failure}"[:400])
    log(event=result["status"], stage=result["stage"], reason=result.get("reason"))
    await _home(flows)
    return result


async def _comment_after_publish(flows: Flows, item: PostItem, published_at: float) -> dict:
    """The first comment inside the post's own job. The post is already confirmed, so nothing here may
    turn it back into failed or uncertain: a stopped account or a broken step only decides the comment."""
    try:
        return await _comment(flows, item, published_at)
    except AccountBlocked as blocked:
        return {"comment": "blocked", "comment_reason": str(blocked)[:300], **blocked_fields(blocked)}
    except Exception as failure:  # e.g. a dropped stream: the send tap may have happened, so never again
        flows.log(event="comment_uncertain", reason=f"{type(failure).__name__}: {failure}"[:300])
        return {"comment": "uncertain", "comment_reason": f"{type(failure).__name__}: {failure}"[:300]}


async def _comment(flows: Flows, item: PostItem, published_at: float, waits=None,
                   max_age_minutes: float | None = None) -> dict:
    try:
        looks = await flows.find_and_comment(item, published_at, waits, max_age_minutes)
        flows.log(event="commented", looks=looks)
        return {"comment": "posted", "comment_looks": looks}
    except CommentUncertain as unseen:
        flows.log(event="comment_uncertain", reason=str(unseen)[:300])
        return {"comment": "uncertain", "comment_reason": str(unseen)[:300]}
    except (StepFailed, PhoneError, AdbError) as failure:
        flows.log(event="comment_skipped", reason=str(failure)[:300])
        try:
            await flows.discard_until_feed()
        except (StepFailed, PhoneError):
            pass
        return {"comment": "skipped", "comment_reason": str(failure)[:300]}


async def _clean_up(flows: Flows, result: dict, media_uri: str | None) -> None:
    device = flows.device
    if result["status"] == "failed":
        try:
            await flows.discard_until_feed()  # the composer may still hold the media
        except (StepFailed, AccountBlocked, PhoneError) as cleanup:
            flows.log(event="cleanup_failed", reason=str(cleanup)[:200])
    if media_uri:
        if result["status"] == "uncertain":
            # An upload may still be running from it; the uncertain review removes it later.
            result["media_left"] = media_uri
            flows.log(event="media_kept", reason="publish not confirmed", uri=media_uri)
        else:
            try:
                await asyncio.to_thread(device.delete_media, media_uri)
            except (PhoneError, AdbError) as error:
                result["media_left"] = media_uri
                flows.log(event="media_not_removed", reason=str(error)[:200])
    await _home(flows)


async def _after_success(flows: Flows) -> None:
    """Linger on the confirmed result, then browse a little before leaving Facebook."""
    try:
        flows.log(event="after_success", action="pause and browse")
        await flows.device.sleep(random.uniform(3.0, 5.0))
        await flows.discard_until_feed()
        await flows.scroll(flows.device.pt(540, 1700), flows.device.pt(540, 1100))
        await flows.device.sleep(random.uniform(2.0, 4.0))
    except Exception as error:
        # Optional browsing cannot undo a confirmed post/comment or cause it to be retried.
        flows.log(event="after_success_skipped", reason=str(error)[:200])


async def _home(flows: Flows) -> None:
    try:
        await flows.device.key(KEY_HOME)
    except Exception as error:  # the stream may already be gone; leaving the app open is harmless
        flows.log(event="home_failed", reason=str(error)[:200])
