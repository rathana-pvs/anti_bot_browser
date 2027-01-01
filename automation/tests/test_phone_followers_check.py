"""Check followers on a phone: the profile, a pull to refresh, one header read, out. No browsing."""
import asyncio

from phone import flows as flows_module
from phone.flows import AccountBlocked, StepFailed
from phone.job import run_followers_check
from phone.screen import Line
from warming_options import normalize_warming_options


class Device:
    width, height = 1080, 2274

    def __init__(self, screens):
        self.screens, self.keys, self.snapshots, self.swipes, self.events = list(screens), [], [], 0, []
        self.clock = 0.0

    def now(self):
        self.clock += 1.0
        return self.clock

    def snapshot(self, name):
        self.snapshots.append(name)

    async def settle(self, **_):
        self.events.append("settle")

    async def sleep(self, _seconds):
        return None

    def pt(self, x, y):
        return (x, y)

    async def read(self):
        self.events.append("read")
        return self.screens.pop(0) if len(self.screens) > 1 else self.screens[0]

    async def key(self, code):
        self.keys.append(code)

    async def swipe(self, *_, **__):
        self.swipes += 1


async def nothing(*_, **__):
    return None


PAGE = [Line("Lens News", (300.0, 700.0)), Line("1.2K followers · 16 following", (300.0, 800.0))]
PERSON = [Line("Dara Sok", (300.0, 700.0)), Line("500 friends", (300.0, 800.0))]


async def never(*_, **__):
    raise AssertionError("profile_to_top drags down, which refreshes at the top of the profile")


async def pull(self, start, end, duration=0.35):
    assert end[1] > start[1]  # a pull down, at the top of the profile: Facebook reloads it
    self.device.events.append("pull")


def patch(monkeypatch, open_profile=nothing):
    monkeypatch.setattr(flows_module.Flows, "open_feed", nothing)
    monkeypatch.setattr(flows_module.Flows, "discard_until_feed", nothing)
    monkeypatch.setattr(flows_module.Flows, "open_profile", open_profile)
    monkeypatch.setattr(flows_module.Flows, "profile_to_top", never)
    monkeypatch.setattr(flows_module.Flows, "scroll", pull)
    browsed = []
    monkeypatch.setattr(flows_module.Flows, "browse", lambda *a, **k: browsed.append(True))
    return browsed


def test_a_page_header_gives_the_followers_without_browsing(monkeypatch):
    browsed = patch(monkeypatch)
    device = Device([PAGE])
    result = asyncio.run(run_followers_check(device, lambda **_: None))
    assert result["status"] == "completed" and result["followers"] == 1200 and result["page_name"] == "Lens News"
    assert result["account_snapshot"] == {"kind": "page", "name": "Lens News", "followers": 1200}
    assert browsed == [] and device.swipes == 0
    # The profile is refreshed before its count is read, so the count is Facebook's latest, not a cached one.
    assert result["refreshed"] is True and device.events.count("pull") == 1
    assert device.events.index("pull") < len(device.events) - 1 - device.events[::-1].index("read")


LOADING = [Line("Loading", (300.0, 700.0))]


def test_a_header_still_loading_after_the_refresh_is_waited_for_not_dragged(monkeypatch):
    patch(monkeypatch)
    device = Device([PAGE, LOADING, PAGE])  # the cached header, then the reload, then the fresh count
    result = asyncio.run(run_followers_check(device, lambda **_: None))
    assert result["followers"] == 1200 and result["refreshes"] == 1
    assert device.events.count("pull") == 1  # every drag down counts: at the top it refreshes


def test_an_unreadable_header_is_read_once_more_then_fails(monkeypatch):
    patch(monkeypatch)
    device = Device([PAGE, LOADING])
    result = asyncio.run(run_followers_check(device, lambda **_: None))
    assert device.events.count("pull") == 2 and result["refreshes"] == 2  # never more than twice
    assert result["status"] == "failed" and "not readable" in result["reason"]
    assert "followers_check_unreadable" in device.snapshots


FEED = [Line("facebook", (200.0, 100.0)), Line("What's on your mind?", (400.0, 200.0)),
        Line("Sok and 3 friends like this", (400.0, 900.0))]


STORY = [Line("BREAKING NEWS", (300.0, 300.0)), Line("Send message", (400.0, 2100.0))]


def menu_route(monkeypatch):
    from phone import job as job_module
    used = []

    async def via_menu(_flows):
        used.append(True)
    monkeypatch.setattr(job_module, "_profile_from_menu", via_menu)
    return used


def test_a_profile_tap_that_left_the_feed_refreshes_nothing(monkeypatch):
    taps = []

    async def tapped(*_, **__):
        taps.append(True)
    patch(monkeypatch, open_profile=tapped)
    menu = menu_route(monkeypatch)
    device = Device([FEED])
    result = asyncio.run(run_followers_check(device, lambda **_: None))
    assert result["status"] == "failed" and "profile did not open" in result["reason"]
    assert device.events.count("pull") == 0  # not one drag on the feed
    assert len(taps) == 1 and menu == [True]  # the picture, then the menu's name
    assert device.snapshots[:2] == ["followers_check_no_profile_1", "followers_check_no_profile_2"]


def test_a_picture_that_opens_the_story_goes_through_the_menu(monkeypatch):
    patch(monkeypatch)
    menu = menu_route(monkeypatch)
    device = Device([STORY] * 10 + [PAGE])  # the Page's story until the wait runs out, then the menu's profile
    result = asyncio.run(run_followers_check(device, lambda **_: None))
    assert menu == [True] and result["followers"] == 1200
    assert device.events.count("pull") == 1  # only the one refresh, on the profile


def test_the_feed_after_a_refresh_stops_the_check(monkeypatch):
    patch(monkeypatch)
    device = Device([PAGE, LOADING, FEED])
    result = asyncio.run(run_followers_check(device, lambda **_: None))
    assert result["status"] == "failed" and "feed showed" in result["reason"]
    assert device.events.count("pull") == 1


def test_the_persons_profile_is_skipped(monkeypatch):
    patch(monkeypatch)
    device = Device([PERSON])
    result = asyncio.run(run_followers_check(device, lambda **_: None))
    assert result["status"] == "skipped" and "followers" not in result
    assert device.events.count("pull") == 0  # a person's profile is not refreshed at all


def test_a_blocked_account_and_a_missed_profile(monkeypatch):
    async def blocked(*_, **__):
        raise AccountBlocked("Facebook logged the account out")
    patch(monkeypatch, open_profile=blocked)
    assert asyncio.run(run_followers_check(Device([PAGE]), lambda **_: None))["status"] == "blocked"

    async def missed(*_, **__):
        raise StepFailed("profile: the profile tap opened the feed instead, 3 times")
    patch(monkeypatch, open_profile=missed)
    result = asyncio.run(run_followers_check(Device([PAGE]), lambda **_: None))
    assert result["status"] == "failed" and "profile tap" in result["reason"]


def test_the_option_is_known():
    assert normalize_warming_options({"check_followers": True})["check_followers"] is True
