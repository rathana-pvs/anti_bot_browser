"""Update email on a phone: which code screens are for the new email, and which ask the existing contact."""
from phone.email_update import EmailUpdater
from phone.screen import Line


class Flows:
    device = log = None


def updater(email="vrathana+61593245247095@yandex.com"):
    flows = Flows()
    flows.log = lambda **_: None
    return EmailUpdater(flows, {"email": email, "mailbox": {}})


def screen(*texts):
    return [Line(text, (100.0, 100.0 + 60 * i)) for i, text in enumerate(texts)]


def test_a_code_sent_to_the_new_email_is_ours():
    assert updater().code_is_for_new_email(screen("Enter confirmation code",
                                                  "Enter the code we sent to vrathana+61593245247095@yandex.com"))
    assert updater().code_is_for_new_email(screen("Check your email", "We sent a code to vr*********@yandex.com"))


def test_a_code_sent_to_the_existing_phone_or_email_is_not():
    assert not updater().code_is_for_new_email(screen("Check your phone", "We sent a code to +1 775-***-**51"))
    assert not updater().code_is_for_new_email(screen("Check your email", "We sent a code to r*****@gmail.com"))
    assert not updater().code_is_for_new_email(screen("Enter confirmation code"))


def test_menu_open_reads_the_screen_once():
    import asyncio

    class Device:
        async def read(self):
            return screen("Roseann Irene", "Your shortcuts", "Settings and privacy")

    flows = Flows()
    flows.log = lambda **_: None
    flows.device = Device()
    from phone.email_update import EmailUpdater
    assert asyncio.run(EmailUpdater(flows, {"email": "a+1@yandex.com", "mailbox": {}}).menu_open()) is True


class MenuDevice:
    """1080 px wide (pt is identity); the screen dims until Back is pressed `dim_backs` times."""
    width, height = 1080, 2274

    def __init__(self, home=None, dim_backs=0):
        self.home, self.dim_backs, self.keys = home, dim_backs, []

    def pt(self, x, y):
        return x, y

    def find_icon(self, name):
        return self.home

    def dimmed(self):
        return len(self.keys) < self.dim_backs

    async def key(self, code):
        self.keys.append(code)

    async def settle(self, **_):
        pass


def menu_updater(device):
    flows = Flows()
    flows.log = lambda **_: None
    flows.device = device
    return EmailUpdater(flows, {"email": "a+1@yandex.com", "mailbox": {}})


def test_the_menu_button_is_the_top_left_icon_when_it_sits_before_the_logo():
    point, place = menu_updater(MenuDevice()).menu_button((293.0, 163.0))
    assert place == "top" and point == (69, 163.0)


def test_a_menu_read_into_the_logo_line_is_the_top_left_icon_though_the_line_centre_is_further_left():
    from phone.screen import Line
    logo = (249.0, 163.0)  # "≡ facebook": the line spans the ☰ too, so its centre sits left of the logo's
    point, place = menu_updater(MenuDevice(home=None)).menu_button(logo, [Line("≡ facebook", logo)])
    assert place == "top" and point == (69, 163.0)


def test_the_menu_button_is_the_last_bottom_tab_when_the_logo_starts_at_the_edge():
    point, place = menu_updater(MenuDevice(home=(90.0, 2075.0))).menu_button((210.0, 163.0))
    assert place == "bottom tab" and point == (989, 2075.0)
    assert menu_updater(MenuDevice(home=None)).menu_button((210.0, 163.0)) is None


def test_a_dim_overlay_is_closed_with_back():
    import asyncio
    from phone.device import KEY_BACK
    device = MenuDevice(dim_backs=1)
    assert asyncio.run(menu_updater(device).clear_overlay("menu")) is True
    assert device.keys == [KEY_BACK]
    clear = MenuDevice()
    assert asyncio.run(menu_updater(clear).clear_overlay("menu")) is False and clear.keys == []


def test_is_dimmed_tells_an_overlay_from_a_normal_screen():
    import numpy as np
    from phone.device import is_dimmed
    light = np.full((1280, 608, 3), 255, np.uint8)
    light[300:700] = 40  # a dark photo in the feed
    assert not is_dimmed(light)
    assert is_dimmed((light * 0.4).astype(np.uint8))
    dark = np.full((1280, 608, 3), 24, np.uint8)
    dark[200:230, 20:400] = 245  # white text in dark mode
    assert not is_dimmed(dark)
    assert is_dimmed((dark * 0.4).astype(np.uint8))


def test_the_menu_button_is_the_last_tab_of_a_tab_bar_under_the_logo():
    point, place = menu_updater(MenuDevice(home=(92.0, 276.0))).menu_button((210.0, 162.0))
    assert place == "top tab" and point == (989, 276.0)


def test_the_menu_opens_after_the_meta_account_sheet_over_the_feed_is_closed():
    """David Robert, December 2026: "Your Meta Account is here" covered the feed; the logo still read but the
    ☰ did not, and the menu was given up on three times over."""
    import asyncio

    from phone import screen as phone_screen

    sheet = [Line("facebook", (210.0, 163.0)), Line("What's on your mind?", (420.0, 300.0)),
             Line("Your Meta Account is", (540.0, 870.0)), Line("here", (540.0, 980.0)),
             Line("Review account", (540.0, 2060.0))]
    feed = [Line("≡ facebook", (240.0, 163.0)), Line("What's on your mind?", (420.0, 300.0))]

    class Device(MenuDevice):
        async def read(self):
            return feed if self.keys else sheet

        async def tap(self, point):
            self.tapped = point

    class SheetFlows:
        def __init__(self, device):
            self.device, self.log = device, (lambda **_: None)

        async def close_interruption(self, lines):
            found = phone_screen.interruption(lines)
            if found:
                await self.device.key(4)
            return bool(found)

        async def wait_for(self, *_, **__):
            return "Settings and privacy", (0, 0), []

        async def discard_until_feed(self):
            raise AssertionError("the logo was on screen")

    device = Device()
    asyncio.run(EmailUpdater(SheetFlows(device), {"email": "a+1@yandex.com", "mailbox": {}}).open_menu())
    assert device.keys == [4] and device.tapped == (69, 163.0)


def test_the_way_to_settings_starts_again_when_a_prompt_left_facebook_on_the_feed():
    """David James, December 2026: a location prompt over Settings and privacy was refused, Facebook went back
    to the feed, and Settings was waited for there until the step failed."""
    import asyncio

    from phone.flows import StepFailed

    feed = [Line("≡ facebook", (240.0, 163.0)), Line("What's on your mind?", (420.0, 300.0))]

    class Device(MenuDevice):
        async def read(self):
            return feed

    upd = menu_updater(Device())
    calls = []

    async def open_settings_list():
        calls.append("menu")

    async def tap_until(step, *_, **__):
        calls.append(step)
        if calls.count("settings") == 1:
            raise StepFailed("settings: none of ['Settings'] appeared")
        raise RuntimeError("reached Meta Account")

    upd.open_settings_list, upd.tap_until = open_settings_list, tap_until
    try:
        asyncio.run(upd.open_contact_info())
    except RuntimeError:
        pass
    assert calls == ["menu", "settings", "menu", "settings"]
