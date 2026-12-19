"""Update email: the Yandex mailbox, saved Facebook passwords, codes read from Facebook's mail, and runs."""
import json
import random
import stat
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import format_datetime

import pytest

from automation.warming_options import normalize_warming_options
from backend.services import android_jobs, email_update, mailbox_otp

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)
PHONE = {"kind": "android_user", "device_serial": "S1", "android_user_id": 19}


def facebook_mail(to: str, subject: str, sent: datetime, sender: str = "security@facebookmail.com",
                  body: str = "We got your request to add this email address to your account.") -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = f'"Facebook" <{sender}>'
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = format_datetime(sent)
    msg.set_content(body)
    return msg


@pytest.fixture
def world(monkeypatch, tmp_path):
    profiles, data = tmp_path / "profiles", tmp_path / "data"
    profiles.mkdir()
    data.mkdir()
    monkeypatch.setattr(email_update, "PROFILES_DIR", profiles)
    monkeypatch.setattr(email_update, "POOL_FILE", data / "email_mailboxes.json")
    monkeypatch.setattr(email_update, "LEGACY_FILE", data / "email_mailbox.json")
    from backend.modules.phone_manager import library
    monkeypatch.setattr(library, "credentials", lambda uid: None)  # never this PC's real backup library
    saved_emails = {}
    monkeypatch.setattr(library, "set_email", lambda uid, email, name=None: saved_emails.__setitem__(uid, email))
    for profile_id, runtime, uid in (("profile_001", PHONE, "61593245247095"), ("profile_002", PHONE, "61500000000002"),
                                     ("pc_001", {"kind": "docker"}, "61500000000003"), ("profile_003", PHONE, "")):
        (profiles / profile_id).mkdir()
        (profiles / profile_id / "config.json").write_text(json.dumps(
            {"id": profile_id, "name": profile_id, "runtime": runtime,
             "account": {"email": "old@mail.com", "facebook_uid": uid}}))
    return {"profiles": profiles, "data": data, "identity_emails": saved_emails}


# --- codes ----------------------------------------------------------------------------------------

def test_plus_addresses_tag_the_mailbox_with_the_account():
    assert mailbox_otp.plus_address("VRathana@Yandex.com", "Profile_012") == "vrathana+profile012@yandex.com"
    assert mailbox_otp.plus_address("vrathana+old@yandex.com", "p1") == "vrathana+p1@yandex.com"
    with pytest.raises(ValueError):
        mailbox_otp.plus_address("not-an-address", "p1")


def test_the_code_comes_from_the_subject_with_its_leading_zero():
    assert mailbox_otp.code_of("063643 is your code to confirm this email", "") == "063643"
    assert mailbox_otp.code_of("Confirm your email", "Here's the code to enter in Facebook: 002735") == "002735"
    assert mailbox_otp.code_of("Ravy commented: 123456", "no number here") is None


def test_only_facebook_mail_for_this_address_sent_after_the_request_counts():
    to = "vrathana+profile001@yandex.com"
    good = facebook_mail(to, "063643 is your code to confirm this email", NOW + timedelta(seconds=20))
    assert mailbox_otp.code_for(good, to, NOW) == "063643"
    # Another account's code in the same inbox.
    assert mailbox_otp.code_for(facebook_mail("vrathana+profile002@yandex.com", "111111 is your code", NOW), to, NOW) is None
    # An old code from an earlier request.
    assert mailbox_otp.code_for(facebook_mail(to, "222222 is your code", NOW - timedelta(minutes=5)), to, NOW) is None
    # A notification, and a look-alike sender.
    assert mailbox_otp.code_for(facebook_mail(to, "Updates for you: 5 new notifications", NOW,
                                              sender="reminders@facebookmail.com"), to, NOW) is None
    assert mailbox_otp.code_for(facebook_mail(to, "333333 is your code", NOW, sender="security@faceb00k.com"), to, NOW) is None
    # A minute of clock difference between Facebook and this computer is allowed.
    assert mailbox_otp.code_for(facebook_mail(to, "444444 is your code", NOW - timedelta(seconds=40)), to, NOW) == "444444"


# --- the mailbox pool ----------------------------------------------------------------------------

def works(address, password, host):
    if password == "bad":
        raise mailbox_otp.MailboxError("The mailbox refused the login")
    return {"ok": True, "facebook_mails": 0}


def add(*lines):
    return email_update.import_mailboxes("\n".join(lines), check=works)


def test_mailboxes_are_imported_as_address_bar_password_lines_and_tested(world):
    result = add("Box1@Yandex.com|abcd efgh ijkl mnop", "box2@yandex.ru|bad", "box3@gmail.com|x",
                 "box4@yandex.com", "box5+tag@yandex.com|x", "# a comment", "")
    assert result["added"] == ["box1@yandex.com", "box2@yandex.ru"]
    assert {r["address"]: r["status"] for r in result["results"]} == {"box1@yandex.com": "ok", "box2@yandex.ru": "failed"}
    assert "Only Yandex" in result["errors"]["box3@gmail.com"]
    assert "address|app_password" in result["errors"]["box4@yandex.com"]
    assert "no +tag" in result["errors"]["box5+tag@yandex.com"]
    path = world["data"] / "email_mailboxes.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert email_update.load_pool()[0]["app_password"] == "abcdefghijklmnop"  # Yandex shows it in groups
    view = email_update.pool_view()
    assert view["working"] == 1 and "abcd" not in json.dumps(view)
    # A second import with the same address replaces its password and tests it again.
    add("box2@yandex.ru|good")
    assert email_update.pool_view()["working"] == 2 and len(email_update.load_pool()) == 2


def test_the_single_mailbox_saved_before_the_pool_is_kept(world):
    (world["data"] / "email_mailbox.json").write_text(json.dumps(
        {"address": "vrathana@yandex.com", "app_password": "apppass", "host": "imap.yandex.com"}))
    assert [entry["address"] for entry in email_update.load_pool()] == ["vrathana@yandex.com"]


def test_accounts_share_working_mailboxes_picked_at_random_and_kept(world):
    add("box1@yandex.com|a", "box3@yandex.com|bad")
    first = email_update.assign("profile_001", random.Random(1))["address"]
    assert first == "box1@yandex.com"  # never the one that cannot log in
    assert email_update.assign("profile_001", random.Random(7))["address"] == first  # kept
    # No limit: another account shares it, with its own +UID address.
    assert email_update.assign("profile_002")["address"] == first
    assert email_update.load_record("profile_002")["email"] == "box1+61500000000002@yandex.com"
    assert sorted(email_update.users()[first]) == ["profile_001", "profile_002"]
    assert email_update.pool_view()["mailboxes"][0]["accounts"] == 2
    # A removed mailbox: an unconfirmed account gets another one next time.
    email_update.remove_mailbox(first)
    with pytest.raises(ValueError, match="No working Yandex mailbox"):
        email_update.assign("profile_001")
    add("box4@yandex.com|d")
    assert email_update.assign("profile_001")["address"] == "box4@yandex.com"


def test_an_account_whose_mailbox_stops_working_waits(world):
    add("box1@yandex.com|a")
    email_update.assign("profile_001")
    email_update.import_mailboxes("box1@yandex.com|bad", check=works)
    with pytest.raises(ValueError, match="cannot log in"):
        email_update.assign("profile_001")


# --- passwords -------------------------------------------------------------------------------------
def test_facebook_passwords_live_outside_the_account_config(world):
    assert email_update.set_password("profile_001", "s3cret pass") is True
    login = world["profiles"] / "profile_001" / "facebook_login.json"
    assert stat.S_IMODE(login.stat().st_mode) == 0o600
    assert "s3cret" not in (world["profiles"] / "profile_001" / "config.json").read_text()
    view = email_update.view("profile_001")
    assert view["has_password"] is True and "s3cret" not in json.dumps(view)
    assert email_update.set_password("profile_001", "") is False and not login.exists()
    with pytest.raises(ValueError):
        email_update.set_password("../etc", "x")


# --- runs -----------------------------------------------------------------------------------------

def test_a_run_is_one_add_email_item_for_phone_accounts_only(world):
    assert email_update.ready_reason("profile_001") is None
    assert "phone accounts only" in email_update.ready_reason("pc_001")
    queue = {"daily_batches": []}
    execution = email_update.add_run(queue, "profile_001", NOW)
    batch = queue["daily_batches"][0]
    post = batch["posts"][0]
    assert email_update.is_email_update_batch(batch) and batch["schedule_window"]["start_now"] is True
    options = normalize_warming_options(post["warming_options"])
    assert post["type"] == "warming" and options["add_email"] is True and options["page_info"] is False
    assert android_jobs.unsupported_reason(post) is None
    assert email_update.open_run(queue, "profile_001") is execution and email_update.open_run(queue, "profile_002") is None


def test_the_runner_file_holds_the_secrets_and_is_removed_when_the_run_ends(world):
    add("vrathana@yandex.com|apppass")
    email_update.set_password("profile_001", "fbpass")
    path = email_update.runner_file("profile_001", "exec_email_1")
    assert "automation_evidence" not in str(path) and stat.S_IMODE(path.stat().st_mode) == 0o600
    value = json.loads(path.read_text())
    assert value == {"email": "vrathana+61593245247095@yandex.com", "facebook_password": "fbpass",
                     "mailbox": {"address": "vrathana@yandex.com", "app_password": "apppass", "host": "imap.yandex.com"}}
    email_update.record_result("profile_001", "exec_email_1", "failed_before_publish", None, "phone not ready")
    assert not path.exists()


def test_a_confirmed_email_becomes_the_accounts_email_and_the_old_one_is_kept_in_the_record(world):
    add("vrathana@yandex.com|apppass")
    email_update.assign("profile_001")
    email_update.mark_queued("profile_001", "exec_email_1")
    assert email_update.view("profile_001")["status"] == "queued"
    email_update.record_result("profile_001", "exec_email_1", "completed",
                               {"status": "completed", "email": "confirmed", "stage": "code"})
    config = json.loads((world["profiles"] / "profile_001" / "config.json").read_text())
    assert config["account"]["email"] == "vrathana+61593245247095@yandex.com"
    record = email_update.load_record("profile_001")
    assert record["status"] == "confirmed" and record["previous_email"] == "old@mail.com"
    # The identity in Phone Manager's library gets it too.
    assert world["identity_emails"] == {"61593245247095": "vrathana+61593245247095@yandex.com"}
    assert "already has its new email" in email_update.ready_reason("profile_001")


def test_a_run_without_a_password_or_a_code_says_so(world):
    add("vrathana@yandex.com|apppass")
    email_update.mark_queued("profile_002", "exec_email_2")
    email_update.record_result("profile_002", "exec_email_2", "failed_before_publish",
                               {"status": "failed", "email": "needs_password", "reason": "Facebook asked for the password"})
    assert email_update.load_record("profile_002")["status"] == "needs_password"
    email_update.record_result("profile_002", "exec_email_3", "failed_before_publish",
                               {"status": "failed", "email": "failed", "reason": "no code within 180 s"})
    record = email_update.load_record("profile_002")
    assert record["status"] == "failed" and record["last_run"]["error"] == "no code within 180 s"
    config = json.loads((world["profiles"] / "profile_002" / "config.json").read_text())
    assert config["account"]["email"] == "old@mail.com"


def test_a_code_asked_from_the_existing_contact_is_a_skip_not_a_failure(world):
    email_update.mark_queued("profile_001", "exec_email_4")
    email_update.record_result("profile_001", "exec_email_4", "completed",
                               {"status": "completed", "email": "needs_existing_otp", "stage": "existing contact code"})
    record = email_update.load_record("profile_001")
    assert record["status"] == "otp_required" and record["last_run"]["outcome"] == "needs_existing_otp"
    assert email_update.ready_reason("profile_001") is None  # can run again later


def test_the_new_email_is_tagged_with_the_facebook_uid(world):
    add("vrathana@yandex.com|apppass", "box2@yandex.com|b")
    email_update.assign("profile_001", random.Random(0))
    email = email_update.load_record("profile_001")["email"]
    assert email.endswith("+61593245247095@" + email.split("@")[1])
    assert email_update.view("profile_001")["new_email"] == email
    # No UID yet: not queued, and no runner file.
    assert "Facebook UID" in email_update.ready_reason("profile_003")
    with pytest.raises(ValueError, match="Facebook UID"):
        email_update.runner_file("profile_003", "exec_email_9")


def test_the_facebook_password_comes_from_the_backup_library_unless_one_is_saved_here(world, monkeypatch):
    from backend.modules.phone_manager import library
    monkeypatch.setattr(library, "credentials",
                        lambda uid: {"password": "from-backup"} if uid == "61593245247095" else None)
    add("vrathana@yandex.com|apppass", "box2@yandex.com|b")
    assert email_update.facebook_password("profile_001") == ("from-backup", "backup")
    assert email_update.facebook_password("profile_002") == ("", None)
    assert json.loads(email_update.runner_file("profile_001", "exec_email_5").read_text())["facebook_password"] == "from-backup"
    email_update.set_password("profile_001", "typed-here")
    assert email_update.facebook_password("profile_001") == ("typed-here", "account")
    view = email_update.view("profile_001")
    assert view["password_source"] == "account" and "typed-here" not in json.dumps(view)


def test_the_library_keeps_the_identity_email(tmp_path, monkeypatch):
    from backend.modules.phone_manager import library
    monkeypatch.setattr(library, "LIBRARY_DIR", tmp_path / "backups")
    library.upsert_identity("61593245247095", "Roseann Irene", "test", password="pw")
    library.set_email("61593245247095", "vrathana+61593245247095@yandex.com")
    library.set_email("61500000000009", "box+61500000000009@yandex.com", "New One")
    rows = {row["uid"]: row for row in library.identities()}
    assert rows["61593245247095"]["email"] == "vrathana+61593245247095@yandex.com"
    assert rows["61593245247095"]["email_confirmed"] and rows["61593245247095"]["has_password"]
    assert rows["61500000000009"]["name"] == "New One"


def test_an_update_email_run_is_not_a_warm_up_visit():
    from backend.services import account_health
    queue = {"daily_batches": []}
    execution = email_update.add_run(queue, "profile_001", NOW)
    execution.update(status="completed", ended_at=NOW.isoformat())
    post = queue["daily_batches"][0]["posts"][0]
    assert account_health.history_kind(post) == "email_update"
    assert account_health.history_kind({"type": "warming", "warming_options": {}}) == "warming"
