"""Update email on a phone: add a new email in Accounts Center and confirm it with the code Facebook mails.

From the feed: ☰, Settings and privacy, Settings, Meta Account, the account's card, Your account's default
contact, Add or edit contact info, Add new contact info, Add email. The email is typed and sent; Facebook may ask for the account's password
first, then shows a code field. The code is read from the mailbox over IMAP (only mail sent to this
email after the request counts) and typed in. The account's other emails are left as they are.

The result's ``email`` says how it ended: ``confirmed``, ``already_added`` (Contact info already lists
it), ``would_add`` (a rehearsal stopped before sending), ``needs_password`` (Facebook asked for a password
and none is saved), ``needs_existing_otp`` (Facebook wants a code sent to the account's existing phone or
email first: skipped by design, nothing typed), or ``failed``. Secrets are never logged: only their length.

The screen texts below were read from Facebook's Android app in December 2026. When Facebook renames a
screen, the step fails with what the screen showed and a fail_ screenshot in the evidence folder.
"""

from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime, timezone
from typing import Callable

from backend.services.adb_client import AdbError
from backend.services.mailbox_otp import Mailbox, MailboxError

from phone.device import KEY_BACK, KEY_ESCAPE, KEY_HOME, PhoneError
from phone.flows import AccountBlocked, Flows, StepFailed, blocked_fields
from phone.screen import Line, Point, feed_bar, feed_title, match, menu_before_logo, same_screen, squash, texts

# The way there, as Facebook's Android app shows it (December 2026): the ☰ left of the "facebook" logo opens
# the menu; Accounts Center is now "Meta Account"; contact info sits under the account's card.
MENU_BUTTON_X = 69          # 1080-wide px: ☰, at the height of the "facebook" logo
LOGO_AFTER_MENU_X = 250     # 1080-wide px: the logo's centre lies right of this when a ☰ sits before it
MENU_TAB_X = 989            # 1080-wide px: the last tab (☰) of the tab bar, at the bottom or under the logo
TOP_TABS_MAX_Y = 500        # 1080-wide px: a tab bar under the logo (the classic layout) lies above this
MENU_TRIES = 3
OVERLAY_BACKS = 2
# Only the menu's own rows: "See more" also shows under long posts in the feed.
MENU_SCREEN = ["Settings and privacy", "Settings & privacy", "Help and support", "Your shortcuts"]
SETTINGS_PRIVACY = ["Settings and privacy", "Settings & privacy"]
META_ACCOUNT = ["Meta Account", "Accounts Center"]
PROFILES_CARD = re.compile(r"^\d+ profiles?$", re.I)
YOUR_ACCOUNT = "Your account"
EDIT_CONTACTS = "Add or edit contact info"
CONTACT_INFO = "Contact info"
ADD_CONTACT = ["Add new contact info", "Add new contact"]
ADD_EMAIL = "Add email"
EMAIL_FIELD = ["Enter email", "Email", "Email address"]
CODE_FIELD = ["Enter confirmation code", "Confirmation code", "Enter code", "Code", "6-digit code"]
NOT_CONFIRMED = "Not confirmed"
FINISH_CONFIRMING = "Finish confirming this email"
SHEET_MARKS = ["Finish confirming", "Add mobile number", "Delete email", "Delete mobile number"]
CLOSE_MARKS = ("X", "×", "x", "✕")
ABOVE_SHEET = (540, 250)  # 1080-wide px: the dimmed screen above a bottom sheet; a tap there closes it
ROW_ABOVE_NOT_CONFIRMED = 53  # 1080-wide px: a row's contact sits this far above its "Not confirmed"
NEXT = ["Next", "Continue", "Confirm", "Submit", "Done"]
PASSWORD_SCREEN = ["Enter your password", "Re-enter your password", "Re-enter password", "Confirm it's you",
                   "Enter password"]
CODE_SCREEN = ["Enter confirmation code", "Enter the code", "confirmation code", "6-digit code", "Enter code",
               "Check your email", "We sent a code", "sent a code", "Check your phone", "Check your text"]
EMAIL_ERRORS = ["already in use", "isn't valid", "is not valid", "Enter a valid", "Something went wrong",
                "Try again later", "already added", "can't add", "already linked"]
CODE_ERRORS = ["isn't right", "incorrect", "doesn't match", "not valid", "expired"]
PASSWORD_ERRORS = ["password you entered is incorrect", "Incorrect password", "wrong password", "password isn't right"]
ADDED = ["Email added", "confirmed", "has been added", "was added"]
BACK_ARROW = "←"
MENU_SCROLLS = 6
TAP_TRIES = 3
LEAVE_STEPS = 12
CODE_WAIT_S = 180
STEP_WAIT_S = 20


class EmailUpdater:
    def __init__(self, flows: Flows, values: dict, dry_run: bool = False):
        self.flows, self.dev, self.log = flows, flows.device, flows.log
        self.email: str = values["email"]
        self.password: str = values.get("facebook_password") or ""
        self.mailbox: dict = values["mailbox"]
        self.dry_run = dry_run

    # --- small steps --------------------------------------------------------------------------
    async def tap_text(self, step: str, any_of: list[str], timeout: float = STEP_WAIT_S, exact: bool = False,
                       whole: tuple[str, ...] = ()) -> tuple[str, list[Line]]:
        found, point, lines = await self.flows.wait_for(step, any_of, timeout=timeout, exact=exact, whole=whole)
        self.log(event="email_update", step=step, tap=found)
        await self.dev.tap(point)
        await self.dev.settle(timeout=2.5)
        return found, lines

    async def scroll_to(self, step: str, wanted: str, scrolls: int = MENU_SCROLLS) -> Point:
        """Swipes down a list until `wanted` shows on its own line, then returns where."""
        dev = self.dev
        lines = await dev.read()
        for _ in range(scrolls):
            point = match(lines, wanted, whole=True)
            if point and dev.pt(0, 250)[1] < point[1] < dev.pt(0, 2150)[1]:
                return point
            await self.flows.scroll(dev.pt(540, 1700), dev.pt(540, 900), duration=0.6)
            await dev.settle(timeout=1.5)
            after = await dev.read()
            if same_screen(lines, after):
                break
            lines = after
        point = match(lines, wanted, whole=True)
        if point:
            return point
        dev.snapshot(f"fail_{step.replace(' ', '_')}_{int(time.time())}")
        raise StepFailed(f"{step}: {wanted!r} not found; screen shows {texts(lines)}")

    async def type_field(self, label_texts: list[str], value: str, kind: str, secret: bool = False) -> None:
        """Taps the field whose placeholder or label reads one of `label_texts` (the lowest one, below the
        title), then enters `value`. A secret is typed, never pasted: the clipboard is shared."""
        dev = self.dev
        fields: list[Line] = []
        lines: list[Line] = []
        deadline = dev.now() + 15
        while not fields and dev.now() < deadline:
            lines = await dev.read()
            fields = [line for line in lines if line.point[1] > dev.pt(0, 300)[1]
                      and any(squash(line.text) == squash(label) for label in label_texts)]
            if not fields:
                await dev.settle(timeout=1.5)
        if not fields:
            # Some screens open with the field already focused and the keyboard up.
            if await asyncio.to_thread(dev.keyboard_shown):
                self.log(event="email_update", step=f"{kind} field", note="already focused")
            else:
                dev.snapshot(f"fail_{kind}_field_{int(time.time())}")
                raise StepFailed(f"{kind} field: none of {label_texts} on screen; {texts(lines)}")
        else:
            await dev.tap(max(fields, key=lambda line: line.point[1]).point)
            await self.flows._wait_for_keyboard()
        if secret:
            self.log(event="input", kind=kind, method="type", length=len(value))
            await dev.type_text(value)
        else:
            await self.flows._enter_text(value, kind)

    async def press_next(self, step: str) -> str:
        dev = self.dev
        if await asyncio.to_thread(dev.keyboard_shown):
            await dev.key(KEY_ESCAPE)
            await dev.settle(timeout=1.0)
        found, _ = await self.tap_text(step, NEXT, exact=True)
        return found

    # --- the way there ------------------------------------------------------------------------
    async def tap_until(self, step: str, tap: list[str], then: list[str], whole: bool = True,
                        timeout: float = STEP_WAIT_S) -> tuple[str, list[Line]]:
        """Taps one of `tap` until one of `then` shows: a tap made while a list still slides in can
        land on nothing (Settings and privacy, right after the menu opens)."""
        flows, dev = self.flows, self.dev
        for attempt in range(1, TAP_TRIES + 1):
            found, point, _ = await flows.wait_for(step, tap, timeout=timeout, whole=tuple(tap) if whole else ())
            await dev.settle(timeout=1.5)
            self.log(event="email_update", step=step, tap=found, attempt=attempt)
            await dev.tap(point)
            try:
                after, _, lines = await flows.wait_for(f"after {step}", then, timeout=8,
                                                       evidence=attempt == TAP_TRIES, whole=tuple(then))
                return after, lines
            except StepFailed:
                if attempt == TAP_TRIES:
                    raise
        raise StepFailed(step)

    async def clear_overlay(self, step: str) -> bool:
        """Facebook sometimes leaves the feed under a dim overlay with nothing on it (a sheet or menu that
        never finished opening); taps go nowhere until Back closes it. True when one was closed."""
        dev = self.dev
        for tries in range(OVERLAY_BACKS):
            if not dev.dimmed():
                return tries > 0
            self.log(event="email_update", step=step, note="dim overlay, back")
            await dev.key(KEY_BACK)
            await dev.settle(timeout=2.0)
        return True

    def menu_button(self, logo: Point, lines: list[Line] = ()) -> tuple[Point, str] | None:
        """The menu's button: the ☰ left of the "facebook" logo, or, when the logo starts at the left edge,
        the last tab of the tab bar, at the bottom or just under the logo (Facebook shows each layout)."""
        dev = self.dev
        if logo[0] > dev.pt(LOGO_AFTER_MENU_X, 0)[0] or feed_title(lines) or menu_before_logo(lines):
            return (dev.pt(MENU_BUTTON_X, 0)[0], logo[1]), "top"
        home = dev.find_icon("home_tab")
        if home and home[1] > dev.height / 2:
            return (dev.pt(MENU_TAB_X, 0)[0], home[1]), "bottom tab"
        if home and logo[1] < home[1] < dev.pt(0, TOP_TABS_MAX_Y)[1]:
            return (dev.pt(MENU_TAB_X, 0)[0], home[1]), "top tab"
        return None

    async def open_menu(self) -> None:
        flows, dev = self.flows, self.dev
        for attempt in range(1, MENU_TRIES + 1):
            await self.clear_overlay("menu")
            lines = await dev.read()
            # A sheet over the feed ("Your Meta Account is here") leaves the logo readable but hides the ☰.
            if await flows.close_interruption(lines):
                await dev.settle(timeout=2.0)
                lines = await dev.read()
            logo = feed_bar(lines)
            if logo is None:
                await flows.discard_until_feed()
                lines = await dev.read()
                logo = feed_bar(lines)
            if logo is None:
                if attempt < MENU_TRIES:  # a screen opening over the feed (see PageCreator.open_menu)
                    self.log(event="email_update", step="menu", action="back to the feed", screen=texts(lines, 6))
                    await dev.settle(timeout=3.0)
                    continue
                raise StepFailed(f"menu: the facebook logo is not on screen; {texts(lines)}")
            button = self.menu_button(logo, lines)
            if button is None:
                # A screen can open over the feed between reading it and finding its tabs (Facebook's
                # location request): the next turn's way back to the feed closes it.
                if attempt < MENU_TRIES:
                    self.log(event="email_update", step="menu button", action="back to the feed", screen=texts(lines, 6))
                    await dev.settle(timeout=3.0)
                    continue
                dev.snapshot(f"fail_menu_button_{int(time.time())}")
                raise StepFailed(f"menu: no ☰ beside the logo and no tab bar; {texts(lines)}")
            point, place = button
            self.log(event="email_update", step="menu button", place=place, attempt=attempt)
            await dev.tap(point)
            try:
                await flows.wait_for("menu", MENU_SCREEN, timeout=10, evidence=attempt == MENU_TRIES)
                await dev.settle(timeout=2.0)  # the menu slides in; a tap before it stops can miss
                return
            except StepFailed:
                if attempt == MENU_TRIES:
                    raise
                if not await self.clear_overlay("menu"):
                    await flows.discard_until_feed()

    async def menu_open(self) -> bool:
        lines = await self.dev.read()
        return any(match(lines, text) for text in MENU_SCREEN)

    async def open_settings_list(self) -> None:
        """The menu's Settings and privacy, opened so its Settings shows. The menu slides in and can close
        again (a tap while it still moves lands on the feed behind it), so it is reopened when it is gone."""
        flows, dev = self.flows, self.dev
        last = ""
        for attempt in range(1, TAP_TRIES + 1):
            if not await self.menu_open():
                await self.open_menu()
            await dev.settle(quiet=1.0, timeout=4.0)  # until the menu stops moving
            point = None
            for wanted in SETTINGS_PRIVACY:
                try:
                    point = await self.scroll_to("settings and privacy", wanted, scrolls=3)
                    break
                except StepFailed as missed:
                    last = str(missed)
            if point is None:
                self.log(event="email_update", step="settings and privacy", attempt=attempt, note="not found, menu again")
                await flows.discard_until_feed()
                continue
            self.log(event="email_update", step="settings and privacy", tap="Settings and privacy", attempt=attempt)
            await dev.tap(point)
            try:
                await flows.wait_for("after settings and privacy", ["Settings"], timeout=8, whole=("Settings",),
                                     evidence=attempt == TAP_TRIES)
                return
            except StepFailed as missed:
                last = str(missed)
        raise StepFailed(f"menu: Settings and privacy did not open; {last[:200]}")

    async def tap_profiles_card(self) -> None:
        """Meta Account's card for this account ("1 profile" under its phone or email)."""
        flows, dev = self.flows, self.dev
        deadline = dev.now() + STEP_WAIT_S
        lines: list[Line] = []
        while dev.now() < deadline:
            lines = await dev.read()
            card = next((line for line in lines if PROFILES_CARD.match(line.text.strip())), None)
            if card:
                self.log(event="email_update", step="account card", tap=card.text)
                await dev.tap(card.point)
                await dev.settle(timeout=2.0)
                return
            flows.check_account(lines)
            await dev.sleep(0.8)
        dev.snapshot(f"fail_account_card_{int(time.time())}")
        raise StepFailed(f"meta account: no account card; {texts(lines)}")

    async def tap_default_contact(self) -> None:
        """Your account's first row: the default phone or email, which leads to Default contact info."""
        flows, dev = self.flows, self.dev
        _, title, lines = await flows.wait_for("your account", [YOUR_ACCOUNT], timeout=STEP_WAIT_S, exact=True)
        low, high = title[1] + dev.pt(0, 80)[1], title[1] + dev.pt(0, 300)[1]
        row = next((line for line in lines if low < line.point[1] < high and line.point[0] < dev.pt(800, 0)[0]), None)
        if row is None:
            dev.snapshot(f"fail_default_contact_{int(time.time())}")
            raise StepFailed(f"your account: no contact row under the title; {texts(lines)}")
        self.log(event="email_update", step="default contact")
        await dev.tap(row.point)
        await dev.settle(timeout=2.0)

    async def open_contact_info(self) -> list[Line]:
        flows, dev = self.flows, self.dev
        for attempt in range(1, TAP_TRIES + 1):
            await self.open_settings_list()
            try:
                await self.tap_until("settings", ["Settings"], META_ACCOUNT)
                break
            except StepFailed:
                # A location prompt over Settings and privacy, once closed, can leave Facebook on the feed
                # (David James, December 2026): the way to Settings starts again from the menu.
                lines = await dev.read()
                if attempt == TAP_TRIES or not (feed_bar(lines) or await self.menu_open()):
                    raise
                self.log(event="email_update", step="settings", attempt=attempt, note="back on the feed, menu again")
        await self.tap_until("meta account", META_ACCOUNT, ["Login and security", "Ad preferences", "Meta Pay"],
                             whole=False, timeout=30)
        await self.tap_profiles_card()
        await self.tap_default_contact()
        await self.tap_until("edit contacts", [EDIT_CONTACTS], ADD_CONTACT)
        _, _, lines = await flows.wait_for("contact info", ADD_CONTACT, timeout=STEP_WAIT_S)
        return lines

    async def leave(self) -> None:
        """Back to Facebook's feed from anywhere on the way. Meta Account's screens ignore Android's Back:
        their own ← (and a sheet's X) close them."""
        dev = self.dev
        for _ in range(LEAVE_STEPS):
            lines = await dev.read()
            if feed_bar(lines) and match(lines, "What's on your mind?"):
                return
            arrow = match(lines, BACK_ARROW, exact=True)
            if any(match(lines, mark) for mark in SHEET_MARKS):
                try:
                    await self.close_sheet()
                except StepFailed:
                    await dev.key(KEY_BACK)
            elif arrow and arrow[1] < dev.pt(0, 400)[1]:
                await dev.tap(arrow)
            else:
                await dev.key(KEY_BACK)
            await dev.settle(timeout=2.0)

    def code_is_for_new_email(self, lines: list[Line]) -> bool:
        """The code screen names the new email: the whole address, or (masked) its domain with the start of
        its name. A screen that names anything else, an existing phone or email, asks for a code we cannot
        read, and the run skips the account as needing that OTP."""
        local, _, domain = self.email.partition("@")
        screen_text = squash(" ".join(line.text for line in lines))
        if squash(self.email) in screen_text:
            return True
        name = squash(local.split("+", 1)[0])
        for line in lines:
            text = line.text.casefold()
            if "@" in text and squash(domain) in squash(text.split("@", 1)[1]):
                shown = squash(text.split("@", 1)[0].split()[-1] if text.split("@", 1)[0].split() else "")
                if shown and name.startswith(shown[:2]):
                    return True
        return False

    async def skip_existing_otp(self, lines: list[Line]) -> tuple[str, str]:
        self.log(event="email_update", outcome="Facebook asks for a code from the account's existing contact; skipped",
                 screen=texts(lines, 6))
        self.dev.snapshot("email_update_existing_otp")
        return "needs_existing_otp", "existing contact code"

    def shows_email(self, lines: list[Line]) -> bool:
        """The new email is on screen. Facebook cuts long addresses ("vrathana+6159…@yandex…") or wraps them
        over lines, so its name and plus tag are enough, read across neighbouring lines."""
        key = squash(self.email.split("@", 1)[0])
        joined = squash("".join(line.text for line in lines))
        return bool(key) and (key in joined or any(key in squash(line.text) for line in lines))

    def listed(self, lines: list[Line]) -> bool:
        return self.shows_email(lines)

    async def confirm_unconfirmed(self) -> tuple[str, str] | None:
        """An earlier run added the email but never confirmed it: Contact info shows it with "Not confirmed".
        Each such row is opened; ours gets Confirm email and the code. None when no row is ours."""
        flows, dev = self.flows, self.dev
        lines = await dev.read()
        rows = [line.point for line in lines if squash(line.text) == squash(NOT_CONFIRMED)]
        for not_confirmed in rows:
            await dev.tap((dev.pt(540, 0)[0], not_confirmed[1] - dev.pt(0, ROW_ABOVE_NOT_CONFIRMED)[1]))
            await dev.settle(timeout=2.5)
            sheet = await dev.read()
            if match(sheet, FINISH_CONFIRMING) and self.shows_email(sheet):
                self.log(event="email_update", step="finish confirming", note="added before, not confirmed")
                link = next((line.point for line in sheet if squash(line.text) in ("email", "confirmemail")
                             and line.point[1] > (match(sheet, FINISH_CONFIRMING) or (0, 0))[1]), None)
                if link is None:
                    dev.snapshot(f"fail_confirm_link_{int(time.time())}")
                    raise StepFailed(f"finish confirming: no Confirm email link; {texts(sheet)}")
                if self.dry_run:
                    return "would_add", "finish confirming"
                requested = datetime.now(timezone.utc)
                await dev.tap(link)
                await dev.settle(timeout=2.5)
                found, _, lines = await flows.wait_for("confirm email", CODE_SCREEN + PASSWORD_SCREEN + [ADD_EMAIL],
                                                       timeout=30)
                if found == ADD_EMAIL:
                    # Confirm email reopens Add email with the address filled in: Next sends a new code.
                    if not self.shows_email(lines):
                        raise StepFailed(f"confirm email: Add email does not show this email; {texts(lines)}")
                    requested = datetime.now(timezone.utc)
                    await self.press_next("resend email")
                    found, _, lines = await flows.wait_for("after email", PASSWORD_SCREEN + CODE_SCREEN + EMAIL_ERRORS,
                                                           timeout=30)
                    if found in EMAIL_ERRORS:
                        dev.snapshot(f"email_update_refused_{int(time.time())}")
                        raise StepFailed(f"Facebook did not take the email: {texts(lines, 8)}")
                return await self.enter_code(requested, found, lines, "finish confirming")
            await self.close_sheet()
        return None

    async def close_sheet(self) -> None:
        """Closes a Meta Account bottom sheet: its ✕ when OCR reads it, else a tap on the dimmed screen above
        it. Android's Back does nothing there."""
        dev = self.dev
        for _ in range(3):
            lines = await dev.read()
            if not any(match(lines, mark) for mark in SHEET_MARKS):
                return
            close = next((line.point for line in lines if line.text.strip() in CLOSE_MARKS
                          and line.point[0] < dev.pt(200, 0)[0]), None)
            await dev.tap(close or dev.pt(*ABOVE_SHEET))
            await dev.settle(timeout=2.0)
        raise StepFailed(f"contact info: a sheet would not close; {texts(await dev.read())}")

    # --- the update ---------------------------------------------------------------------------
    async def run(self) -> tuple[str, str]:
        """(outcome, stage)."""
        flows, dev = self.flows, self.dev
        lines = await self.open_contact_info()
        await dev.settle(timeout=2.0)
        unconfirmed = await self.confirm_unconfirmed()
        if unconfirmed:
            return unconfirmed
        lines = await dev.read()
        if self.listed(lines):  # an unconfirmed one was handled above, so a listed one is confirmed
            self.log(event="email_update", outcome="already listed in Contact info")
            dev.snapshot("email_update_already_listed")
            return "already_added", "contact info"
        await self.tap_until("add new contact", ADD_CONTACT, [ADD_EMAIL])
        await self.tap_until("add email", [ADD_EMAIL], EMAIL_FIELD)
        await self.type_field(EMAIL_FIELD, self.email, "email")
        dev.snapshot("email_update_typed")
        if self.dry_run:
            self.log(event="email_update", action="dry run: not sending")
            return "would_add", "email typed"
        requested = datetime.now(timezone.utc)
        await self.press_next("send email")
        stage = "sent"
        found, _, lines = await flows.wait_for("after email", PASSWORD_SCREEN + CODE_SCREEN + EMAIL_ERRORS,
                                               timeout=30)
        if found in EMAIL_ERRORS:
            dev.snapshot(f"email_update_refused_{int(time.time())}")
            raise StepFailed(f"Facebook did not take the email: {texts(lines, 8)}")
        return await self.enter_code(requested, found, lines, "sent")

    async def enter_code(self, requested: datetime, found: str, lines: list[Line], stage: str) -> tuple[str, str]:
        """From the screen after Next (or Confirm email): the password if asked, then the mailed code."""
        flows, dev = self.flows, self.dev
        if found in PASSWORD_SCREEN:
            if not self.password:
                dev.snapshot("email_update_needs_password")
                return "needs_password", "password"
            stage = "password"
            await self.type_field(["Password"], self.password, "password", secret=True)
            await self.press_next("password")
            found, _, lines = await flows.wait_for("after password", CODE_SCREEN + PASSWORD_ERRORS + EMAIL_ERRORS,
                                                   timeout=30)
            if found in PASSWORD_ERRORS:
                dev.snapshot(f"email_update_bad_password_{int(time.time())}")
                raise StepFailed("Facebook says the saved password is wrong")
            if found in EMAIL_ERRORS:
                dev.snapshot(f"email_update_refused_{int(time.time())}")
                raise StepFailed(f"Facebook did not take the email: {texts(lines, 8)}")
        await dev.settle(timeout=2.0)
        lines = await dev.read()
        if not self.code_is_for_new_email(lines):
            return await self.skip_existing_otp(lines)
        stage = "code"
        self.log(event="email_update", step="waiting for the code", mailbox=self.mailbox.get("host"))
        code = await asyncio.to_thread(self._wait_code, requested)
        if not code:
            dev.snapshot(f"email_update_no_code_{int(time.time())}")
            raise StepFailed(f"no code for this email reached the mailbox within {CODE_WAIT_S} s")
        self.log(event="email_update", step="code found", length=len(code))
        await self.type_field(CODE_FIELD, code, "code")
        await self.press_next("confirm code")
        return await self.confirmed(), stage

    async def confirmed(self) -> str:
        """After the code: an error on the code screen fails; otherwise the code screen goes and Facebook
        says the email was added, or Contact info lists it."""
        dev = self.dev
        deadline = dev.now() + 40
        left = False
        lines: list[Line] = []
        while dev.now() < deadline:
            lines = await dev.read()
            self.flows.check_account(lines)
            if any(match(lines, text) for text in CODE_ERRORS):
                dev.snapshot(f"email_update_code_refused_{int(time.time())}")
                raise StepFailed(f"Facebook did not take the code: {texts(lines, 8)}")
            on_code = any(match(lines, text) for text in CODE_SCREEN)
            left = left or not on_code
            if left and (any(match(lines, text) for text in ADDED) or self.listed(lines)):
                dev.snapshot("email_update_done")
                return "confirmed"
            if left and await self.flows.close_interruption(lines):
                continue
            await dev.sleep(1.0)
        dev.snapshot(f"email_update_unclear_{int(time.time())}")
        raise StepFailed(f"the code was sent, but Facebook did not show the email as added; {texts(lines)}")

    def _wait_code(self, requested: datetime) -> str | None:
        box = Mailbox(self.mailbox["address"], self.mailbox["app_password"], self.mailbox.get("host") or "")
        try:
            return box.wait_for_code(self.email, requested, timeout=CODE_WAIT_S)
        finally:
            box.close()


async def run_email_update(device, values: dict, log: Callable[..., None], dry_run: bool = False) -> dict:
    """Adds and confirms `values["email"]`. `completed` when it ended with a known outcome (see the
    module's notes); `blocked` when the account needs review; `failed` otherwise."""
    flows = Flows(device, log)
    updater = EmailUpdater(flows, values, dry_run)
    result: dict = {"status": "failed", "stage": "open", "email": "failed", "address": values.get("email")}
    begun = device.now()
    try:
        try:
            await flows.open_feed()
        except StepFailed:
            # An earlier run may have left Facebook on a Meta Account screen, which Back cannot close.
            await updater.leave()
            await flows.open_feed()
        result["stage"] = "contact info"
        outcome, stage = await updater.run()
        result.update(email=outcome, stage=stage)
        result["status"] = "failed" if outcome == "needs_password" else "completed"
        if outcome == "needs_password":
            result["reason"] = "Facebook asked for the account's password and none is saved."
    except AccountBlocked as blocked:
        result.update(status="blocked", reason=str(blocked), **blocked_fields(blocked))
    except (StepFailed, PhoneError, AdbError, MailboxError) as failure:
        result["reason"] = str(failure)[:400]
        device.snapshot(f"email_update_failed_{int(time.time())}")
    except Exception as failure:
        result["reason"] = f"{type(failure).__name__}: {failure}"[:400]
        device.snapshot(f"email_update_failed_{int(time.time())}")
    finally:
        result["seconds"] = round(device.now() - begun)
        log(event=result["status"], stage=result["stage"], outcome=result["email"], reason=result.get("reason"))
        try:
            await updater.leave()  # out of Meta Account and Settings, back to the feed
            await device.key(KEY_HOME)
        except Exception as error:
            log(event="home_failed", reason=str(error)[:200])
    return result
