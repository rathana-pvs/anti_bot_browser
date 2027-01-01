"""Phone flows against scripted screens: reaching the feed, the publish rules and the first comment."""

import asyncio
import os
import sys
import tempfile
import unittest

import numpy as np
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(1, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from phone import screen  # noqa: E402
from phone.flows import (AccountBlocked, Flows, NotAReel, PostItem, PublishUncertain, StepFailed)  # noqa: E402
from phone import device as phone_device, job  # noqa: E402
from phone import flows as flows_module  # noqa: E402
from phone.screen import Line  # noqa: E402


def lines(*items):
    """("text", y) pairs as OCR lines at x 100."""
    return [Line(text, (100.0, float(y))) for text, y in items]


class FakeDevice:
    """Screens come from `screens` in order (the last one repeats); time is virtual."""

    def __init__(self, screens=None):
        self.screens = list(screens or [[]])
        self.t = 0.0
        self.actions = []
        self.icons = {}
        self.deleted = []
        self.images = []
        self.width = 576
        self.height = 1216
        self.keyboard = []  # answers to keyboard_shown, in order; then False

    def now(self):
        return self.t

    async def sleep(self, seconds):
        self.t += seconds

    async def settle(self, quiet=0.6, timeout=5.0):
        self.t += 0.5

    async def read(self):
        self.t += 0.3
        return self.screens.pop(0) if len(self.screens) > 1 else self.screens[0]

    def find_icon(self, name, below=None, above=None):
        point = self.icons.get(name)
        if callable(point):  # a different answer per call
            point = point()
        return point if point and (below is None or point[1] > below) and (above is None or point[1] < above) else None

    def keyboard_shown(self):
        return self.keyboard.pop(0) if self.keyboard else False

    def focus(self):
        return "com.facebook.katana/.LoginActivity"

    def launch_facebook(self):
        raise phone_device.PhoneError("no launcher intent on this fake phone")

    def restart_facebook(self):
        self.actions.append(("restart_facebook",))
        self.t += 3
        return "com.facebook.katana/.LoginActivity"

    def image(self):
        return self.images.pop(0) if len(self.images) > 1 else (self.images[0] if self.images else None)

    def judged_image(self):
        return self.image()

    def snapshot(self, name):
        self.actions.append(("snapshot", name))
        return f"/evidence/{name}.png"

    def pt(self, x, y):
        return x * self.width / 1080, y * self.width / 1080

    async def tap(self, point):
        self.actions.append(("tap", point))
        self.t += 1

    async def swipe(self, start, end, duration=0.35):
        self.actions.append(("swipe", start, end))
        self.t += 1

    async def drag(self, start, end, hold=1.0, duration=1.2):
        self.actions.append(("drag", start, end))
        self.t += 2

    async def keep_awake(self, now=False):
        self.actions.append(("wake",))

    async def key(self, code):
        self.actions.append(("key", code))

    async def paste(self, text):
        self.actions.append(("paste", text))

    def put_media(self, path, name):
        return "content://agent/media/1"

    def delete_media(self, uri):
        self.deleted.append(uri)


class ProfileWithCards(FakeDevice):
    """A profile whose Posts tab shows only after enough swipes (`None`: never)."""

    def __init__(self, swipes_to_tabs):
        super().__init__([lines(("What's on your mind?", 300))])
        self.swipes_to_tabs = swipes_to_tabs
        self.reads = 0

    async def read(self):
        self.t += 0.3
        self.reads += 1
        if self.reads <= 2:  # the composer, read twice before the profile picture is tapped
            return self.screens[0]
        swipes = sum(action[0] == "swipe" for action in self.actions)
        if self.swipes_to_tabs is not None and swipes >= self.swipes_to_tabs:
            return lines(("Posts", 900))
        return lines(("0 followers", 300), ("Get more out of your profile", 550))


def run(coroutine):
    return asyncio.run(coroutine)


class ScreenTests(unittest.TestCase):
    def test_long_text_matches_ignoring_spaces_and_punctuation(self):
        found = lines(("Morningcoffee, test#3 by the river", 400))
        self.assertEqual(screen.match(found, "Morning coffee test #3"), (100.0, 400.0))
        self.assertIsNone(screen.match(found, "Morning", exact=True))

    def test_post_ages(self):
        self.assertEqual(screen.post_age_minutes("Just now ·"), 0)
        self.assertEqual(screen.post_age_minutes("7m"), 7)
        self.assertEqual(screen.post_age_minutes("2h ·"), 120)
        self.assertEqual(screen.post_age_minutes("Yesterday"), 24 * 60)
        self.assertIsNone(screen.post_age_minutes("Morning coffee"))
        # A label before the time on its line (Erika Edith, December 2026: the reel was there, read as no time).
        self.assertEqual(screen.post_age_minutes("AI content · 6m ·"), 6)
        self.assertEqual(screen.post_age_minutes("AI content · Just now ·"), 0)
        self.assertEqual(screen.post_age_minutes("Edited • 2h"), 120)
        self.assertIsNone(screen.post_age_minutes("A long caption that happens to end with · 5m"))
        self.assertIsNone(screen.post_age_minutes("AI content · 5 minutes of fame"))

    def test_caption_key_keeps_readable_english_only(self):
        self.assertEqual(screen.caption_key("Sunset at the beach tonight 🌅"), "Sunset at the beach ")
        self.assertEqual(screen.caption_key("ព្រះអាទិត្យលិច 🌅"), "")

    def test_both_discard_prompts(self):
        self.assertEqual(screen.discard_button(lines(("Discard changes?", 500), ("DISCARD", 700))), (100.0, 700.0))
        self.assertEqual(screen.discard_button(lines(("Want to finish your post later?", 500),
                                                     ("Discard post", 800))), (100.0, 800.0))
        self.assertIsNone(screen.discard_button(lines(("DISCARD", 700))))

    def test_unfinished_post_prompts_are_discarded(self):
        self.assertEqual(screen.discard_button(lines(("Continue editing your last post?", 500), ("CONTINUE EDITING", 640),
                                                     ("DISCARD", 800))), (100.0, 800.0))
        self.assertEqual(screen.discard_button(lines(("Continue editing your last reel?", 500), ("Discard", 800))), (100.0, 800.0))
        self.assertEqual(screen.discard_button(lines(("Save your draft?", 500), ("Discard draft", 800))), (100.0, 800.0))

    def test_reel_draft_sheet_is_discarded(self):
        self.assertEqual(screen.discard_button(lines(("Save this reel as a draft?", 500), ("Save as draft", 600),
                                                     ("Keep editing", 700), ("Discard video", 800))), (100.0, 800.0))

    def test_permission_prompt_is_denied(self):
        kind, action, point = screen.interruption(lines(("Allow Facebook to send you notifications?", 500),
                                                        ("Allow", 700), ("Don't allow", 800)))
        self.assertEqual((kind, action, point), ("permission prompt", "tap", (100.0, 800.0)))

    def test_logged_out(self):
        self.assertTrue(screen.logged_out(lines(("Log in", 900), ("Create new account", 1100))))

    def test_confirm_human_is_a_checkpoint(self):
        shown = lines(("facebook", 60), ("Carl Kendrick, confirm you\u2019re human to use your profile", 500),
                      ("Continue", 700))
        self.assertTrue(screen.checkpoint(shown))

    def test_confirm_human_stops_the_feed_step_as_blocked(self):
        device = FakeDevice([lines(("facebook", 60), ("Carl Kendrick, confirm you're human to use your profile", 500),
                                   ("Continue", 700))])
        with self.assertRaises(AccountBlocked):
            run(Flows(device, lambda **e: None).discard_until_feed())
        self.assertNotIn(("key", flows_module.KEY_BACK), device.actions)


TOOLBAR = os.path.join(os.path.dirname(__file__), "fixtures", "reel_editor_toolbar.png")


def toolbar(label=None, caption=True):
    """OCR of the reel editor in reel_editor_toolbar.png (592 x 1280): its tools, the blue button's label
    (None for an icon alone) and, by default, a video caption with the word "next" in it."""
    found = [Line("Add audio", (244.0, 90.0)), Line("Audio", (51.0, 1208.0)), Line("Edit", (138.0, 1208.0)),
             Line("Effects", (223.0, 1208.0)), Line("Text", (310.0, 1208.0)), Line("Stickers", (397.0, 1208.0))]
    if caption:
        found.append(Line("What does the next", (241.0, 493.0)))
    if label is not None:
        found.append(Line(label, (545.0, 1208.0)))
    return found


def toolbar_image():
    import cv2
    return cv2.imread(TOOLBAR)


class ActionButtonTests(unittest.TestCase):
    def test_blue_button_is_found_by_colour_in_a_real_editor_frame(self):
        x, y = screen.blue_button(toolbar_image())
        self.assertAlmostEqual(x, 545, delta=4)
        self.assertAlmostEqual(y, 1156, delta=4)

    def test_its_label_is_read_under_it_and_a_caption_saying_next_is_ignored(self):
        button = screen.action_button(toolbar("Next"), toolbar_image())
        self.assertEqual((button.label, button.kind), ("Next", "forward"))
        self.assertAlmostEqual(button.point[1], 1156, delta=4)

    def test_icons_read_as_stray_letters_do_not_spoil_the_label(self):
        found = toolbar("Next") + [Line("e", (545.0, 1156.0))]  # the arrow, read as a letter
        self.assertEqual(screen.action_button(found, toolbar_image()).label, "Next")

    def test_a_tool_label_beside_the_button_is_not_part_of_its_label(self):
        # Seen on a phone: the editor's new Captions tool, read with the button as "Captions Next".
        for found in (toolbar("Captions Next"), toolbar("Next") + [Line("Captions", (530.0, 1190.0))]):
            with self.subTest(found=found[-1].text):
                button = screen.action_button(found, toolbar_image())
                self.assertEqual((button.label, button.kind), ("Next", "forward"))

    def test_a_wide_blue_bar_is_seen_whole_and_its_label_read(self):
        import cv2
        image = np.full((1280, 592, 3), 20, np.uint8)
        cv2.rectangle(image, (20, 1170), (572, 1222), (255, 101, 8), -1)  # a full-width Share now bar
        button = screen.action_button([Line("Share now", (296.0, 1196.0))], image)
        self.assertEqual((button.label, button.kind), ("Share now", "publish"))
        self.assertAlmostEqual(button.point[0], 296, delta=4)

    def test_labels_are_sorted_into_forward_publish_and_unknown(self):
        cases = {"Next": "forward", "→ Next": "forward", "Continue": "forward", "Contlnue": "forward",
                 "Share": "publish", "Share now": "publish", "Shore": "publish", "POST": "publish",
                 "Publish": "publish", "Proceed": "unknown", "What does the next": "unknown", "": ""}
        for text, kind in cases.items():
            with self.subTest(text=text):
                self.assertEqual(screen.label_kind(text), kind)

    def test_short_words_must_be_exact_so_the_text_tool_is_not_next(self):
        self.assertEqual(screen.label_kind("Text"), "unknown")
        self.assertEqual(screen.label_kind("Nexl"), "unknown")

    def test_blue_in_the_video_is_not_a_button(self):
        image = np.full((1280, 592, 3), 20, np.uint8)
        import cv2
        cv2.circle(image, (450, 600), 40, (255, 101, 8), -1)  # BGR Facebook blue, mid-video
        self.assertIsNone(screen.blue_button(image))

    def test_without_a_frame_only_a_known_label_alone_on_its_line_counts(self):
        self.assertIsNone(screen.action_button(toolbar(), None))
        button = screen.action_button(toolbar("→ Next"), None)
        self.assertEqual((button.point, button.kind), ((545.0, 1208.0), "forward"))

    def test_editor_is_recognised_by_its_toolbar(self):
        self.assertTrue(screen.reel_editor_shown(toolbar()))
        self.assertFalse(screen.reel_editor_shown([Line("Edit your text", (100.0, 1208.0))]))


class ReelEditorButtonTests(unittest.TestCase):
    def flows(self, editor, image):
        device = FakeDevice([lines(("Gallery", 280)), editor, lines(("Describe your reel", 300))])
        device.images = [image]
        return device, Flows(device, lambda **e: None)

    def test_a_renamed_forward_button_is_tapped_at_its_blue_shape(self):
        device, flows = self.flows(toolbar("Continue"), toolbar_image())
        run(flows._pick_reel())
        x, y = [a[1] for a in device.actions if a[0] == "tap"][-1]
        self.assertAlmostEqual(x, 545, delta=4)
        self.assertAlmostEqual(y, 1156, delta=4)

    def test_an_icon_without_a_label_is_tapped_once_the_toolbar_shows(self):
        device, flows = self.flows(toolbar(), toolbar_image())
        run(flows._pick_reel())
        self.assertAlmostEqual([a[1] for a in device.actions if a[0] == "tap"][-1][0], 545, delta=4)

    def test_an_icon_without_a_label_or_toolbar_is_not_tapped(self):
        # No composer after it: the screen stays as it is until the wait runs out.
        device = FakeDevice([lines(("Gallery", 280)), [Line("Add audio", (244.0, 90.0))]])
        device.images = [toolbar_image()]
        flows = Flows(device, lambda **e: None)
        with self.assertRaises(StepFailed):
            run(flows._pick_reel())
        self.assertEqual(len([a for a in device.actions if a[0] == "tap"]), 1)  # the gallery cell only

    def test_a_publish_label_is_never_tapped(self):
        device, flows = self.flows(toolbar("Share now"), toolbar_image())
        with self.assertRaisesRegex(StepFailed, "would post before the caption"):
            run(flows._pick_reel())
        self.assertEqual(len([a for a in device.actions if a[0] == "tap"]), 1)
        self.assertTrue(any(a[0] == "snapshot" and a[1].startswith("fail_reel_editor_button") for a in device.actions))

    def test_a_composer_opened_straight_from_the_picker_is_taken_as_is(self):
        # Facebook's "New reel" layout: no editor, the caption field first and Share now blue below it.
        composer = [Line("New reel", (296.0, 100.0)), Line("Add a caption...", (100.0, 574.0)),
                    Line("Who can see this reel?", (172.0, 689.0)), *toolbar("Share now")]
        device, flows = self.flows(composer, toolbar_image())
        run(flows._pick_reel())
        self.assertEqual(len([a for a in device.actions if a[0] == "tap"]), 1)  # the gallery cell only
        self.assertFalse(any(a[0] == "snapshot" for a in device.actions))

    def test_next_may_open_the_new_reel_composer_with_add_a_caption(self):
        # Seen on a phone: the editor's Next opens "New reel" with "Add a caption..." and a blue Share now.
        composer = [Line("New reel", (296.0, 100.0)), Line("Add a caption...", (100.0, 574.0)), *toolbar("Share now")]
        device = FakeDevice([lines(("Gallery", 280)), toolbar("Next"), composer])
        device.images = [toolbar_image()]
        run(Flows(device, lambda **e: None)._pick_reel())
        self.assertEqual(len([a for a in device.actions if a[0] == "tap"]), 2)  # the gallery cell, then Next
        self.assertFalse(any(a[0] == "snapshot" for a in device.actions))

    def loading_device(self, before, ready_at, title="New reel"):
        """`before` screens in order, then the composer (`title`) spinning (a greyed Share now) until
        `ready_at` seconds of virtual time, then its caption field."""
        loading = [Line(title, (296.0, 100.0)), Line("Share now", (330.0, 1160.0))]
        composer = [Line(title, (296.0, 100.0)), Line("Describe your reel...", (100.0, 574.0)), *toolbar("Share now")]

        class Loading(FakeDevice):
            async def read(self):
                self.t += 0.3
                if self.screens:
                    return self.screens.pop(0)
                return composer if self.t >= ready_at else loading

        device = Loading(list(before))
        device.images = [toolbar_image()]
        return device

    def test_next_into_a_loading_new_reel_waits_for_its_caption_field(self):
        # Seen on a phone: Next opened "New reel" with a spinner and a greyed Share now for over 10 s.
        device = self.loading_device([lines(("Gallery", 280)), toolbar("Next")], ready_at=40)
        run(Flows(device, lambda **e: None)._pick_reel())
        self.assertEqual(len([a for a in device.actions if a[0] == "tap"]), 2)  # the gallery cell, then Next
        self.assertFalse(any(a[0] == "snapshot" for a in device.actions))

    def test_a_loading_new_reel_straight_from_the_picker_is_waited_for(self):
        device = self.loading_device([lines(("Gallery", 280))], ready_at=30)
        run(Flows(device, lambda **e: None)._pick_reel())
        self.assertEqual(len([a for a in device.actions if a[0] == "tap"]), 1)  # the gallery cell only

    def test_next_into_a_loading_reel_settings_waits_for_its_caption_field(self):
        """profile_440, December 2026: Reel settings opened with a spinner and a grey Share now, and the job
        stopped, taking it for an editor button that would post."""
        device = self.loading_device([lines(("Gallery", 280)), toolbar("Next")], ready_at=40, title="Reel settings")
        run(Flows(device, lambda **e: None)._pick_reel())
        self.assertEqual(len([a for a in device.actions if a[0] == "tap"]), 2)  # the gallery cell, then Next
        self.assertFalse(any(a[0] == "snapshot" for a in device.actions))

    def test_a_reel_settings_that_never_loads_fails_without_tapping_share_now(self):
        device = self.loading_device([lines(("Gallery", 280)), toolbar("Next")], ready_at=10_000, title="Reel settings")
        with self.assertRaisesRegex(StepFailed, "still loading"):
            run(Flows(device, lambda **e: None)._pick_reel())
        self.assertEqual(len([a for a in device.actions if a[0] == "tap"]), 2)

    def test_a_new_reel_that_never_loads_fails_without_tapping_share_now(self):
        device = self.loading_device([lines(("Gallery", 280)), toolbar("Next")], ready_at=10_000)
        with self.assertRaisesRegex(StepFailed, "still loading"):
            run(Flows(device, lambda **e: None)._pick_reel())
        self.assertEqual(len([a for a in device.actions if a[0] == "tap"]), 2)
        self.assertTrue(any(a[0] == "snapshot" and a[1].startswith("fail_reel_composer_loading")
                            for a in device.actions))

    def test_an_unknown_label_stops_with_its_word(self):
        device, flows = self.flows(toolbar("Proceed"), toolbar_image())
        with self.assertRaisesRegex(StepFailed, "'Proceed'"):
            run(flows._pick_reel())
        self.assertEqual(len([a for a in device.actions if a[0] == "tap"]), 1)


class StuckUploadTests(unittest.TestCase):
    feed = lines(("facebook", 100), ("What's on your mind?", 200))
    stuck = lines(("facebook", 100), ("What's on your mind?", 200), ("Upload error. See details", 490))
    sheet = lines(("We're unable to upload your reel at this time.", 960), ("Try again", 1040),
                  ("Save to device", 1118), ("Discard post", 1196))

    def test_an_older_stuck_reel_is_discarded_never_tried_again(self):
        device = FakeDevice([self.sheet, self.feed])
        flows = Flows(device, lambda **e: None)
        flows.feed_lines = self.stuck
        run(flows._clear_stuck_uploads())
        self.assertEqual([a for a in device.actions if a[0] == "tap"], [("tap", (100.0, 490.0)), ("tap", (100.0, 1196.0))])
        self.assertEqual(flows.others_upload_errors, 0)
        self.assertTrue(any(a[0] == "snapshot" and a[1].startswith("stuck_upload") for a in device.actions))

    def test_a_stuck_reel_without_discard_is_kept_and_counted_as_another_reels(self):
        device = FakeDevice([lines(("We're unable to upload your reel at this time.", 960), ("Try again", 1040)),
                             self.stuck])
        flows = Flows(device, lambda **e: None)
        flows.feed_lines = self.stuck
        run(flows._clear_stuck_uploads())
        self.assertEqual([a for a in device.actions if a[0] == "tap"], [("tap", (100.0, 490.0))])
        self.assertIn(("key", 4), device.actions)
        self.assertEqual(flows.others_upload_errors, 1)

    def test_a_feed_with_no_stuck_reel_is_not_touched(self):
        device = FakeDevice([self.feed])
        flows = Flows(device, lambda **e: None)
        flows.feed_lines = self.feed
        run(flows._clear_stuck_uploads())
        self.assertEqual(device.actions, [])


class CreateReelTests(unittest.TestCase):
    def pick(self, picker_after_taps):
        """The profile's Create reel was tapped once already; the picker opens after `picker_after_taps` taps."""
        profile = lines(("ZDT Tribune", 530), ("followers", 606), ("Create reel", 810))

        class Profile(FakeDevice):
            async def read(self):
                self.t += 0.3
                taps = 1 + sum(a[0] == "tap" for a in self.actions)
                return lines(("Gallery", 280)) if taps >= picker_after_taps else profile

        device = Profile()
        flows = Flows(device, lambda **e: None)

        async def editor(*args, **kwargs):
            return None, lines(("Describe your reel", 300))

        with patch.object(flows, "_wait_reel_editor", editor):
            run(flows._pick_reel(retap="Create reel"))
        return device

    def test_create_reel_is_tapped_again_when_the_profile_stays_up(self):
        device = self.pick(picker_after_taps=2)
        taps = [a[1] for a in device.actions if a[0] == "tap"]
        self.assertEqual(taps[0], (100.0, 810.0))  # Create reel again, then the gallery cell
        self.assertEqual(len(taps), 2)

    def test_create_reel_is_not_tapped_again_when_the_picker_opens(self):
        device = self.pick(picker_after_taps=1)
        self.assertEqual(len([a for a in device.actions if a[0] == "tap"]), 1)  # the gallery cell only

    def test_create_reel_is_tapped_again_only_once(self):
        with self.assertRaises(StepFailed):
            self.pick(picker_after_taps=99)


class FeedTests(unittest.TestCase):
    def test_facebook_opens_by_tapping_the_icon_ocr_found(self):
        device = FakeDevice([lines(("Play Store", 900)), lines(("Facebook", 500)),
                             lines(("facebook", 100), ("What's on your mind?", 200))])
        run(Flows(device, lambda **e: None).open_feed())
        self.assertIn(("tap", (100.0, 500.0 - device.pt(0, 110)[1])), device.actions)

    def test_the_drawer_label_is_not_taken_for_facebook_and_facebook_is_opened_again(self):
        drawer = lines(("Facebook", 500), ("Gmail", 500))
        feed = lines(("facebook", 100), ("What's on your mind?", 200))

        class SlowStart(FakeDevice):
            """Facebook stays behind the launcher until its icon is tapped a second time."""
            def focus(self):
                taps = sum(a[0] == "tap" for a in self.actions)
                return "com.facebook.katana/.LoginActivity" if taps >= 2 else "com.google.android.apps.nexuslauncher/.NexusLauncherActivity"

            async def tap(self, point):
                await super().tap(point)
                if sum(a[0] == "tap" for a in self.actions) == 2:
                    self.screens = [feed]

        device = SlowStart([lines(("Play Store", 900)), drawer, drawer, lines(("Play Store", 900)), drawer])
        events = []
        run(Flows(device, lambda **e: events.append(e)).open_feed())
        icon = (100.0, 500.0 - device.pt(0, 110)[1])
        self.assertEqual([a[1] for a in device.actions if a[0] == "tap"], [icon, icon])
        self.assertNotIn(("key", flows_module.KEY_BACK), device.actions)
        self.assertTrue(any(e.get("action") == "reopen facebook" for e in events))

    def test_a_slow_cold_start_is_waited_for_not_tapped_again(self):
        """Charles Julian, December 2026: the launcher stayed in front for a few seconds after the tap."""
        home = lines(("Facebook", 776), ("Play Store", 1776))
        feed = lines(("facebook", 100), ("What's on your mind?", 200))

        class ColdStart(FakeDevice):
            def focus(self):
                if self.t < 6:
                    return "com.google.android.apps.nexuslauncher/.NexusLauncherActivity"
                self.screens = [feed]
                return "com.facebook.katana/.LoginActivity"

        device = ColdStart([home, home])
        run(Flows(device, lambda **e: None).open_feed())
        self.assertEqual(sum(a[0] == "tap" for a in device.actions), 1)

    def test_the_home_screen_is_left_for_facebook_only_twice(self):
        class Launcher(FakeDevice):
            def focus(self):
                return "com.google.android.apps.nexuslauncher/.NexusLauncherActivity"

        device = Launcher([lines(("Play Store", 900), ("Gmail", 900))])
        flows = Flows(device, lambda **e: None)
        reopened = []

        async def launch():
            reopened.append(1)
        flows._launch_facebook = launch
        with self.assertRaises(StepFailed):
            run(flows.discard_until_feed())
        self.assertEqual(len(reopened), 2)

    def test_when_the_icon_cannot_reach_the_feed_facebook_is_started_by_its_launcher_intent(self):
        feed = lines(("facebook", 100), ("What's on your mind?", 200))

        class IntentOpens(FakeDevice):
            started = 0

            def launch_facebook(self):
                self.started += 1
                self.screens = [feed]
                return "com.facebook.katana/.LoginActivity"

        device = IntentOpens([lines(("Play Store", 900))])   # no Facebook icon anywhere
        events = []
        run(Flows(device, lambda **e: events.append(e)).open_feed())
        self.assertEqual(device.started, 1)
        self.assertTrue(any(e.get("place") == "launcher intent" and e.get("activity") for e in events))

    def test_an_intent_that_fails_too_fails_the_step_with_both_reasons(self):
        class Refused(FakeDevice):
            def launch_facebook(self):
                raise phone_device.PhoneError("Android has no launcher activity")

        with self.assertRaises(StepFailed) as failed:
            run(Flows(Refused([lines(("Play Store", 900))]), lambda **e: None).open_feed())
        self.assertIn("icon was not found", str(failed.exception))
        self.assertIn("launcher intent failed too", str(failed.exception))

    def test_a_stopped_account_is_not_retried_by_intent(self):
        class Never(FakeDevice):
            def launch_facebook(self):
                raise AssertionError("must not start Facebook again")

        device = Never([lines(("Play Store", 900)), lines(("Facebook", 500)), lines(("Confirm your identity", 300))])
        with self.assertRaises(AccountBlocked):
            run(Flows(device, lambda **e: None).open_feed())

    def test_facebook_s_new_logged_out_screen_stops_the_job_with_its_own_words(self):
        """Erika Marguerite, December 2026: "Join Facebook" passed for a leftover screen; Back closed Facebook."""
        welcome = lines(("English (US)", 260), ("Join Facebook", 1350), ("Get started", 1900),
                        ("I already have a profile", 2030), ("Meta", 2135))
        device = FakeDevice([welcome])
        with self.assertRaises(AccountBlocked) as stopped:
            run(Flows(device, lambda **e: None).discard_until_feed())
        self.assertEqual(stopped.exception.kind, flows_module.LOGGED_OUT)
        self.assertIn("Facebook is logged out on this phone", str(stopped.exception))
        self.assertIn("Join Facebook", str(stopped.exception))
        self.assertNotIn(("key", flows_module.KEY_BACK), device.actions)

    def test_the_logged_out_window_is_known_by_name_when_its_words_are_not_read(self):
        class LoggedOut(FakeDevice):
            def focus(self):
                return "com.facebook.katana/com.facebook.bloks.facebook.loggedout.FbExperimentalLoggedOutBloksActivity"

        device = LoggedOut([lines(("English (US)", 260))])
        with self.assertRaises(AccountBlocked) as stopped:
            run(Flows(device, lambda **e: None).discard_until_feed())
        self.assertEqual(stopped.exception.kind, flows_module.LOGGED_OUT)
        self.assertNotIn(("key", flows_module.KEY_BACK), device.actions)

    def test_an_unknown_screen_is_logged_by_its_own_words(self):
        events = []
        device = FakeDevice([lines(("Something new", 400))])
        with self.assertRaises(StepFailed):
            run(Flows(device, lambda **e: events.append(e)).discard_until_feed())
        unknown = [e for e in events if e.get("event") == "unknown screen"]
        self.assertTrue(unknown and "Something new" in unknown[0]["screen"])

    def test_the_home_screen_weather_widget_is_not_a_location_prompt_and_facebook_is_reopened(self):
        """Erika Marguerite, December 2026: "turn on location" in the launcher's weather widget was answered with
        Back eight times, and Facebook was never opened again."""
        home = lines(("Mon, Dec 28", 280), ("Facebook", 650), ("Location unavailable", 1200),
                     ("info near you, turn on location", 1285), ("Settings", 1400), ("Play Store", 1800))

        class Launcher(FakeDevice):
            def focus(self):
                return "com.google.android.apps.nexuslauncher/.NexusLauncherActivity"

        device = Launcher([home])
        flows = Flows(device, lambda **e: None)
        reopened = []

        async def launch():
            reopened.append(1)
        flows._launch_facebook = launch
        with self.assertRaises(StepFailed):
            run(flows.discard_until_feed())
        self.assertEqual(len(reopened), flows_module.LAUNCHES)
        self.assertFalse(run(flows.close_interruption(home)))

    def test_confirm_identity_is_a_checkpoint_never_closed_with_not_now(self):
        """Caroline Thompson, December 2026: Not now was tapped on it twice while her reel uploaded."""
        prompt = lines(("Confirm identity", 300), ("Not now", 900))
        device = FakeDevice([prompt])
        with self.assertRaises(AccountBlocked) as stopped:
            run(Flows(device, lambda **e: None).close_interruption(prompt))
        self.assertEqual(stopped.exception.kind, flows_module.IDENTITY_VERIFICATION)
        self.assertFalse(any(a[0] == "tap" for a in device.actions))


    def test_a_location_prompt_over_facebook_is_still_refused(self):
        prompt = lines(("Turn on location", 600), ("Not now", 900))
        device = FakeDevice([prompt])
        self.assertTrue(run(Flows(device, lambda **e: None).close_interruption(prompt)))
        self.assertEqual(device.actions, [("tap", prompt[1].point)])

    def test_the_contact_sharing_sheet_is_closed_before_the_drawer_swipe(self):
        sheet = lines(("Play Store", 900), ("Add your info", 990), ("Share your contact info", 1025),
                      ("Receive only", 1198), ("Share", 1198))
        device = FakeDevice([sheet, lines(("Play Store", 900)), lines(("Facebook", 500)),
                             lines(("facebook", 100), ("What's on your mind?", 200))])
        run(Flows(device, lambda **e: None).open_feed())
        keys = [a for a in device.actions if a[0] in ("key", "swipe")]
        back = keys.index(("key", flows_module.KEY_BACK))
        self.assertLess(back, next(i for i, a in enumerate(keys) if a[0] == "swipe"))
        self.assertIn(("tap", (100.0, 500.0 - device.pt(0, 110)[1])), device.actions)

    def test_a_contact_sharing_sheet_after_the_swipe_is_closed_and_the_drawer_opened_again(self):
        sheet = lines(("Play Store", 900), ("Receive only", 1198), ("Share", 1198))
        device = FakeDevice([lines(("Play Store", 900)), sheet, lines(("Facebook", 500)),
                             lines(("facebook", 100), ("What's on your mind?", 200))])
        run(Flows(device, lambda **e: None).open_feed())
        self.assertEqual(sum(a[0] == "swipe" for a in device.actions), 2)
        self.assertIn(("key", flows_module.KEY_BACK), device.actions)
        self.assertIn(("tap", (100.0, 500.0 - device.pt(0, 110)[1])), device.actions)

    def test_facebook_on_the_home_screen_is_tapped_there_without_opening_the_drawer(self):
        device = FakeDevice([lines(("Thu, Nov 19", 280), ("Facebook", 776), ("Play Store", 1776)),
                             lines(("facebook", 100), ("What's on your mind?", 200))])
        run(Flows(device, lambda **e: None).open_feed())
        self.assertIn(("tap", (100.0, 776.0 - device.pt(0, 110)[1])), device.actions)
        self.assertFalse(any(a[0] == "swipe" for a in device.actions))
        self.assertEqual(device.actions[0], ("wake",))

    def test_a_drawer_that_did_not_open_is_opened_again_never_swiping_down(self):
        home = lines(("Play Store", 900))
        device = FakeDevice([home, home, home, lines(("Facebook", 500)),
                             lines(("facebook", 100), ("What's on your mind?", 200))])
        run(Flows(device, lambda **e: None).open_feed())
        swipes = [a for a in device.actions if a[0] == "swipe"]
        self.assertEqual(len(swipes), 3)
        self.assertTrue(all(end[1] < start[1] for _, start, end in swipes))  # every swipe goes up
        self.assertIn(("tap", (100.0, 500.0 - device.pt(0, 110)[1])), device.actions)

    def test_the_drawer_step_fails_after_three_swipes_up(self):
        device = FakeDevice([lines(("Play Store", 900))])
        with self.assertRaises(StepFailed):
            run(Flows(device, lambda **e: None).open_feed())
        self.assertEqual(sum(a[0] == "swipe" for a in device.actions), flows_module.DRAWER_OPENS)


class HomeIconTests(unittest.TestCase):
    class Launcher(FakeDevice):
        def focus(self):
            return "com.google.android.apps.nexuslauncher/.NexusLauncherActivity"

    def test_the_icon_is_dragged_from_the_drawer_to_an_empty_top_spot(self):
        home = lines(("Thu, Nov 19", 280), ("Play Store", 1776), ("Gmail", 1776))
        device = self.Launcher([home, lines(("Facebook", 640)), lines(("Facebook", 776), ("Play Store", 1776))])
        self.assertTrue(run(Flows(device, lambda **e: None).pin_to_home_screen()))
        drags = [a for a in device.actions if a[0] == "drag"]
        self.assertEqual(drags, [("drag", (100.0, 640.0 - device.pt(0, 110)[1]), device.pt(810, 750))])

    def test_a_spot_with_an_app_label_near_it_is_skipped(self):
        home = [screen.Line("Calendar", device_pt(810, 860))]
        self.assertEqual(flows_module.home_drop_spot(home, device_pt), device_pt(270, 750))
        crowded = [screen.Line("App", device_pt(x, y + 110)) for x, y in flows_module.HOME_DROP_SPOTS]
        self.assertIsNone(flows_module.home_drop_spot(crowded, device_pt))

    def test_an_icon_already_on_the_home_screen_is_left_alone(self):
        device = self.Launcher([lines(("Facebook", 776))])
        self.assertTrue(run(Flows(device, lambda **e: None).pin_to_home_screen()))
        self.assertFalse(any(a[0] in ("drag", "swipe") for a in device.actions))

    def test_a_drag_that_left_no_icon_reports_false_with_evidence(self):
        home = lines(("Play Store", 1776))
        device = self.Launcher([home, lines(("Facebook", 640)), home])
        self.assertFalse(run(Flows(device, lambda **e: None).pin_to_home_screen()))
        self.assertTrue(any(a[0] == "snapshot" and a[1].startswith("fail_home_icon") for a in device.actions))

    def test_the_drawer_label_after_a_drag_that_never_started_is_not_taken_for_the_home_screen(self):
        class StillInDrawer(FakeDevice):
            def focus(self):
                return "com.google.android.apps.nexuslauncher/.NexusLauncherActivity" if self.t < 0 else "other"
        device = StillInDrawer([lines(("Play Store", 1776)), lines(("Facebook", 640))])
        self.assertFalse(run(Flows(device, lambda **e: None).pin_to_home_screen()))

    def test_get_ready_adds_the_icon_before_opening_facebook(self):
        flows = Flows(FakeDevice(), lambda **e: None)
        order = []

        async def pin():
            order.append("pin")
            return True

        async def feed():
            order.append("feed")
            raise StepFailed("stop here")
        flows.pin_to_home_screen, flows.open_feed = pin, feed
        with self.assertRaises(StepFailed):
            run(flows.get_ready())
        self.assertEqual(order, ["pin", "feed"])


def device_pt(x, y):
    return x * 576 / 1080, y * 576 / 1080


class FeedScrollTests(unittest.TestCase):
    def test_a_scrolled_feed_taps_home_before_swiping(self):
        device = FakeDevice([lines(("facebook", 100)),
                             lines(("facebook", 100), ("What's on your mind?", 200))])
        device.icons["home_tab"] = (48.0, 1211.0)
        run(Flows(device, lambda **e: None).discard_until_feed())
        self.assertEqual(device.actions, [("tap", (48.0, 1211.0))])

    def test_the_prompt_without_the_feed_bar_taps_home_not_back(self):
        """Back there left Facebook for the home screen, job after job (Anlo Hemiel, December 2026)."""
        unread = lines(("2:38", 20), ("What's on your mind?", 300), ("Anlo Hemiel", 200))
        device = FakeDevice([unread, lines(("facebook", 100), ("What's on your mind?", 200))])
        device.icons["home_tab"] = (48.0, 1211.0)
        run(Flows(device, lambda **e: None).discard_until_feed())
        self.assertEqual([a for a in device.actions if a[0] in ("tap", "key")], [("tap", (48.0, 1211.0))])
        self.assertEqual(sum(a[0] == "snapshot" and a[1].startswith("feed_bar_unread") for a in device.actions), 1)

    def test_the_prompt_without_the_feed_bar_or_a_home_tab_is_backed_out_of(self):
        device = FakeDevice([lines(("What's on your mind?", 300)), lines(("facebook", 100), ("What's on your mind?", 200))])
        run(Flows(device, lambda **e: None).discard_until_feed())
        self.assertEqual([a for a in device.actions if a[0] in ("tap", "key")], [("key", 4)])

    def test_the_video_first_layout_opens_the_feed_tab(self):
        """Newer Facebook opens on a full-screen video tab; the posts feed is the newspaper tab at the bottom."""
        video = lines(("facebook", 50), ("+", 50), ("846", 400), ("Follow", 550))
        device = FakeDevice([video, lines(("facebook", 50), ("What's on your mind?", 200))])
        device.icons["feed_tab"] = (144.0, 1105.0)
        run(Flows(device, lambda **e: None).discard_until_feed())
        self.assertEqual(device.actions, [("tap", (144.0, 1105.0))])

    def test_the_feed_tab_titled_feed_counts_as_the_feed(self):
        """Its top bar reads "≡ Feed" instead of the "facebook" logo."""
        video = lines(("12:38", 20), ("facebook", 50), ("846", 400))
        feed = lines(("12:38", 20), ("≡ Feed", 50), ("+", 50), ("What's on your mind?", 95), ("Click Trend", 220))
        device = FakeDevice([video, feed])
        device.icons["feed_tab"] = (144.0, 1105.0)
        run(Flows(device, lambda **e: None).discard_until_feed())
        self.assertEqual(device.actions, [("tap", (144.0, 1105.0))])

    def test_the_meta_account_sheet_over_the_feed_is_closed_with_back(self):
        sheet = lines(("12:48", 20), ("≡ Feed", 50), ("Click Trend", 140), ("Your Meta Account is", 280),
                      ("here", 310), ("Only your Facebook profile is in this account. Choose which", 600),
                      ("profiles are in your Meta Account anytime.", 615), ("Review account", 650))
        device = FakeDevice([sheet, lines(("12:48", 20), ("≡ Feed", 50), ("What's on your mind?", 95))])
        run(Flows(device, lambda **e: None).discard_until_feed())
        self.assertEqual(device.actions, [("key", 4)])

    def test_a_post_saying_feed_is_not_the_top_bar(self):
        from phone.screen import feed_bar
        self.assertIsNone(feed_bar(lines(("12:38", 20), ("4", 20), ("Stories", 90), ("Alex", 300), ("Feed", 600))))
        self.assertIsNotNone(feed_bar(lines(("12:38", 20), ("Feed", 50), ("What's on your mind?", 95))))

    def test_the_logo_counts_with_the_menu_read_into_its_line_but_no_other_text_does(self):
        """PP-OCRv6 reads the ☰ before the logo into its line ("≡ facebook", "三 facebook")."""
        from phone.screen import feed_bar, menu_before_logo
        for logo in ("facebook", "≡ facebook", "三 facebook", "三facebook", " ≡ facebook "):
            with self.subTest(logo=logo):
                self.assertEqual(feed_bar(lines(("12:38", 20), (logo, 90))), (100.0, 90.0))
                self.assertEqual(menu_before_logo(lines((logo, 90))), logo.strip() != "facebook")
        for other in ("Facebook", "Keep Facebook open.", "I love facebook", "E facebook", "≡≡ facebook", "facebook!"):
            with self.subTest(other=other):
                self.assertIsNone(feed_bar(lines(("12:38", 20), (other, 90))))
                self.assertFalse(menu_before_logo(lines((other, 90))))

    def test_home_that_does_not_reach_the_composer_falls_back_to_swiping(self):
        device = FakeDevice([lines(("facebook", 100))] * 3 +
                            [lines(("facebook", 100), ("What's on your mind?", 200))])
        device.icons["home_tab"] = (48.0, 1211.0)
        run(Flows(device, lambda **e: None).discard_until_feed())
        self.assertEqual([action[0] for action in device.actions], ["tap", "tap", "swipe", "swipe"])

    def test_a_short_home_tap_gets_a_second_one(self):
        device = FakeDevice([lines(("facebook", 100)), lines(("facebook", 100)),
                             lines(("facebook", 100), ("What's on your mind?", 200))])
        device.icons["home_tab"] = (48.0, 1211.0)
        run(Flows(device, lambda **e: None).discard_until_feed())
        self.assertEqual(device.actions, [("tap", (48.0, 1211.0))] * 2)

    def test_a_hidden_tab_bar_is_flicked_back_before_home_is_tapped(self):
        class HiddenBar(FakeDevice):
            def find_icon(self, name, below=None):  # the tab bar shows only after a swipe
                return (48.0, 1211.0) if name == "home_tab" and any(a[0] == "swipe" for a in self.actions) else None

        device = HiddenBar([lines(("facebook", 100)),
                            lines(("facebook", 100), ("What's on your mind?", 200))])
        events = []
        run(Flows(device, lambda **e: events.append(e)).discard_until_feed())
        self.assertEqual([action[0] for action in device.actions], ["swipe", "tap"])
        _, start, end = device.actions[0]
        self.assertGreater(end[1], start[1])  # a flick up the feed (finger moves down), towards the top
        self.assertIn({"event": "feed", "action": "reveal tab bar"}, events)
        self.assertIn({"event": "feed", "action": "tap Home", "attempt": 1}, events)

    def test_start_post_recovers_the_scrolled_feed_before_opening_gallery(self):
        for kind in ("photo", "reel"):
            with self.subTest(kind=kind):
                feed = lines(("facebook", 100), ("What's on your mind?", 200))
                device = FakeDevice([lines(("facebook", 100)), feed, feed,
                                     lines(("Gallery", 900)), lines(("Gallery", 200))])
                device.icons["home_tab"] = (48.0, 1211.0)
                flows = Flows(device, lambda **e: None)

                async def compose():
                    await flows.open_gallery()

                async def caption(item):
                    pass

                with patch.object(flows, "_compose_from_gallery", compose), \
                        patch.object(flows, "write_caption", caption):
                    run(flows.start_post(PostItem(kind, "Clip")))
                taps = [action for action in device.actions if action[0] != "snapshot"]
                self.assertEqual(taps[:2], [("tap", (48.0, 1211.0)), ("tap", (100.0, 200.0))])

    def test_start_post_does_not_compose_if_home_and_swipes_cannot_recover_feed(self):
        device = FakeDevice([lines(("facebook", 100))])
        device.icons["home_tab"] = (48.0, 1211.0)
        flows = Flows(device, lambda **e: None)
        with patch.object(flows, "_compose_from_gallery") as compose, self.assertRaises(StepFailed):
            run(flows.start_post(PostItem("reel", "Clip")))
        compose.assert_not_called()

    def test_the_last_try_reaching_the_top_counts(self):
        device = FakeDevice([lines(("facebook", 100))] * 8 + [lines(("facebook", 100), ("What's on your mind?", 200))])
        run(Flows(device, lambda **e: None).discard_until_feed())

    def test_a_left_over_reel_is_discarded_on_the_way_to_the_feed(self):
        device = FakeDevice([lines(("New reel", 50), ("Share now", 1200)), lines(("Audio", 400)),
                             lines(("Save this reel as a draft?", 700), ("Discard video", 900)),
                             lines(("facebook", 100), ("What's on your mind?", 200))])
        run(Flows(device, lambda **e: None).discard_until_feed())
        self.assertIn(("tap", (100.0, 900.0)), device.actions)
        self.assertEqual([action for action in device.actions if action[0] == "tap"], [("tap", (100.0, 900.0))])

    def test_a_feed_never_reaching_the_top_fails_with_a_frame(self):
        device = FakeDevice([lines(("facebook", 100))])
        with self.assertRaises(StepFailed):
            run(Flows(device, lambda **e: None).discard_until_feed())
        self.assertTrue(any(action[0] == "snapshot" for action in device.actions))

    def test_account_problems_stop_the_step(self):
        device = FakeDevice([lines(("Log in", 900), ("Create new account", 1100))])
        with self.assertRaises(AccountBlocked):
            run(Flows(device, lambda **e: None).wait_for("feed", ["What's on your mind?"]))


class KeepAwakeTests(unittest.TestCase):
    def device(self, awake):
        class Client:
            calls = []

            def screen_awake(self, serial):
                return awake.pop(0)

            def wake_screen(self, serial):
                self.calls.append("wake")

            def lock_screen_showing(self, serial):
                return False
        events = []
        device = phone_device.PhoneDevice("S", 12, phone_device.Path(tempfile.mkdtemp()),
                                          lambda **e: events.append(e), client=Client())
        return device, Client.calls, events

    def test_a_screen_gone_off_in_a_long_wait_is_woken_without_input(self):
        device, calls, events = self.device([False])
        device._awake_checked -= phone_device.AWAKE_CHECK_S
        with patch.object(phone_device.time, "sleep", lambda s: None):
            run(device.keep_awake())
        self.assertEqual(calls, ["wake"])
        self.assertIn({"event": "screen", "state": "off", "action": "woke"}, events)

    def test_the_phone_is_asked_at_most_every_check_interval(self):
        device, calls, _ = self.device([True])
        device._awake_checked -= phone_device.AWAKE_CHECK_S
        run(device.keep_awake())
        run(device.keep_awake())  # within the interval: the phone is not asked again
        self.assertEqual(calls, [])


class ApprovalScreenTests(unittest.TestCase):
    APPROVAL = "com.facebook.katana/com.facebook.fxcal.approvefromanotherdevice.BloksApproveFromAnotherDeviceActivity"
    FEED = "com.facebook.katana/com.facebook.katana.LoginActivity"

    def real_device(self, focus):
        class Client:
            def focused_window(self, serial):
                return focus.pop(0) if len(focus) > 1 else focus[0]

        class Session:
            sent = []

            async def send(self, message):
                self.sent.append(message)
        folder = tempfile.mkdtemp()
        device = phone_device.PhoneDevice("S", 12, phone_device.Path(folder), lambda **e: None, client=Client())
        device.session, device.width, device.height = Session(), 576, 1280
        Session.sent = []
        return device

    def quickly(self):
        real_sleep = asyncio.sleep

        async def no_wait(seconds):
            await real_sleep(0)
        return patch.object(phone_device.asyncio, "sleep", no_wait)

    def test_input_waits_until_the_screen_closes(self):
        device = self.real_device([self.APPROVAL, self.APPROVAL, self.FEED])
        with self.quickly():
            run(device.tap((100, 200)))
        self.assertEqual(len(device.session.sent), 2)

    def test_nothing_is_sent_while_the_screen_stays_up(self):
        for act in (lambda d: d.tap((100, 200)), lambda d: d.swipe((1, 2), (3, 4)), lambda d: d.key(4)):
            device = self.real_device([self.APPROVAL])
            with self.quickly(), patch.object(phone_device, "APPROVAL_WAIT_S", 0.01):
                with self.assertRaises(phone_device.ApprovalScreenUp):
                    run(act(device))
            self.assertEqual(device.session.sent, [])

    def test_input_goes_through_on_other_screens(self):
        device = self.real_device([self.FEED])
        with self.quickly():
            run(device.key(4))
        self.assertEqual(device.session.sent, [{"type": "key", "keycode": 4}])


class PublishTests(unittest.TestCase):
    def test_unconfirmed_publish_is_uncertain(self):
        device = FakeDevice([lines(("Posting... Keep Facebook open.", 300))])
        flows = Flows(device, lambda **e: None)
        with self.assertRaises(PublishUncertain):
            run(flows.wait_published(PostItem("photo", "Morning coffee test"), tapped=0.0))

    def test_photo_is_confirmed_by_caption_and_just_now(self):
        device = FakeDevice([lines(("Posting...", 300)),
                             lines(("facebook", 100), ("What's on your mind?", 200), ("Just now", 400),
                                   ("Morning coffee test", 500))])
        took = run(Flows(device, lambda **e: None).wait_published(PostItem("photo", "Morning coffee test"), 0.0))
        self.assertLess(took, 5)

    def test_photo_counts_as_published_once_its_bar_stays_gone(self):
        feed = lines(("facebook", 100), ("What's on your mind?", 200), ("New York Knicks", 400))
        device = FakeDevice([lines(("facebook", 100), ("Posting... Keep Facebook open.", 300))] * 3 + [feed])
        flows = Flows(device, lambda **e: None)
        took = run(flows.wait_published(PostItem("photo", "Morning coffee test"), 0.0))
        self.assertGreaterEqual(took, 30)
        self.assertLess(took, 45)
        self.assertTrue(flows.upload_seen)

    def test_photo_bar_blinking_away_is_not_yet_published(self):
        feed = lines(("facebook", 100), ("What's on your mind?", 200))
        bar = lines(("facebook", 100), ("Posting...", 300))
        device = FakeDevice([bar] + [feed] * 10 + [bar] + [feed])
        took = run(Flows(device, lambda **e: None).wait_published(PostItem("photo", "Morning coffee test"), 0.0))
        self.assertGreater(took, 40)

    def test_photo_bar_showing_for_three_minutes_is_uncertain(self):
        device = FakeDevice([lines(("facebook", 100), ("Posting... Keep Facebook open.", 300))])
        with self.assertRaisesRegex(PublishUncertain, "still showed its Posting bar"):
            run(Flows(device, lambda **e: None).wait_published(PostItem("photo", "Morning coffee test"), 0.0))
        self.assertLess(device.now(), 190)

    def test_photo_bar_gone_after_an_upload_error_is_still_uncertain(self):
        retrying = lines(("facebook", 100), ("Upload error. Retrying...", 300))
        feed = lines(("facebook", 100), ("What's on your mind?", 200))
        device = FakeDevice([retrying, feed])
        with self.assertRaises(PublishUncertain):
            run(Flows(device, lambda **e: None).wait_published(PostItem("photo", "Morning coffee test"), 0.0))

    def test_caption_misread_by_ocr_still_counts_once_the_field_is_filled(self):
        caption = "White House officials recognize that choosing a press secretary with Supreme Court clerk"
        device = FakeDevice([lines(("Describe your reel", 300)),
                             lines(("Reel Settings", 50), ("vnite House omciais recognize tnat", 300))])
        run(Flows(device, lambda **e: None).write_caption(PostItem("reel", caption)))

    def test_caption_drawn_a_moment_after_paste_counts(self):
        device = FakeDevice([lines(("Describe your reel", 300)), lines(("Describe your reel", 300)),
                             lines(("New reel", 50), ("is...See more", 300))])
        run(Flows(device, lambda **e: None).write_caption(PostItem("reel", "A long story")))

    def test_field_still_empty_after_paste_fails_with_a_screenshot(self):
        device = FakeDevice([lines(("Describe your reel", 300))])
        with self.assertRaisesRegex(StepFailed, "still empty"):
            run(Flows(device, lambda **e: None).write_caption(PostItem("reel", "A long story")))
        self.assertTrue(any(a[0] == "snapshot" and a[1].startswith("fail_caption") for a in device.actions))

    def test_a_post_with_no_caption_leaves_the_field_empty(self):
        for kind, prompt in (("reel", "Describe your reel"), ("photo", "What's on your mind?")):
            device = FakeDevice([lines((prompt, 300))])
            run(Flows(device, lambda **e: None).write_caption(PostItem(kind, "")))
            self.assertFalse([a for a in device.actions if a[0] in ("paste", "type", "tap", "snapshot")])

    def test_new_reel_screen_goes_straight_to_share_now(self):
        device = FakeDevice([lines(("New reel", 50), ("Share now", 1200))])
        order = []
        original = device.tap

        async def tap(point):
            order.append(("tap", point))
            await original(point)
        device.tap = tap
        events = []
        run(Flows(device, lambda **e: events.append(e)).publish(lambda: order.append("recorded")))
        self.assertEqual(order, ["recorded", ("tap", (100.0, 1200.0))])
        self.assertEqual(events[-1]["event"], "about_to_publish")

    def test_empty_composer_after_a_reel_is_not_the_feed(self):
        composer = lines(("< Create post", 100), ("What's on your mind?", 400))
        device = FakeDevice([composer])
        with self.assertRaises(PublishUncertain):
            run(Flows(device, lambda **e: None).wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertIn(("key", 4), device.actions)

    def test_reel_is_confirmed_on_the_feed_after_leaving_the_composer(self):
        device = FakeDevice([lines(("< Create post", 100), ("What's on your mind?", 400)),
                             lines(("facebook", 100), ("What's on your mind?", 200), ("Posting...", 300)),
                             lines(("facebook", 100), ("What's on your mind?", 200))])
        run(Flows(device, lambda **e: None).wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertEqual([a for a in device.actions if a[0] != "snapshot"], [("key", 4)])

    def test_reel_is_not_confirmed_when_the_upload_bar_blinks_away(self):
        feed = lines(("facebook", 100), ("What's on your mind?", 200))
        bar = lines(("facebook", 100), ("Posting...", 300))
        device = FakeDevice([bar, feed, feed, bar, bar, feed])
        took = run(Flows(device, lambda **e: None).wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertGreater(took, 20)

    def test_reel_marks_its_upload_seen_only_when_the_bar_showed(self):
        feed = lines(("facebook", 100), ("What's on your mind?", 200))
        seen = Flows(FakeDevice([lines(("facebook", 100), ("Posting...", 300)), feed]), lambda **e: None)
        run(seen.wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertTrue(seen.upload_seen)
        unseen = Flows(FakeDevice([feed]), lambda **e: None)
        run(unseen.wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertFalse(unseen.upload_seen)

    def test_long_upload_keeps_waiting_past_the_confirm_limit(self):
        device = FakeDevice([lines(("Posting...", 300))] * 200 + [lines(("facebook", 100))])
        took = run(Flows(device, lambda **e: None).wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertGreater(took, 300)

    def test_upload_that_never_ends_stays_uncertain(self):
        device = FakeDevice([lines(("Posting...", 300))])
        flows = Flows(device, lambda **e: None)
        with self.assertRaises(PublishUncertain):
            run(flows.wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertGreater(device.now(), 880)

    def test_a_long_upload_logs_often_enough_for_the_silence_limit(self):
        # The manager stops a runner that prints nothing for 12 minutes after the publish tap.
        device = FakeDevice([lines(("Posting...", 300))])
        events = []
        with self.assertRaises(PublishUncertain):
            run(Flows(device, lambda **e: events.append((device.now(), e))).wait_published(PostItem("reel", "Clip"), 0.0))
        times = [0.0] + [t for t, e in events if e.get("event") == "upload"] + [device.now()]
        self.assertLess(max(b - a for a, b in zip(times, times[1:])), 2 * 60)

    def test_an_upload_error_whose_details_offer_no_try_again_is_uncertain(self):
        device = FakeDevice([lines(("facebook", 100), ("Uploading reel...", 300)),
                             lines(("facebook", 100), ("Upload error. See details", 300)),
                             lines(("Your reel couldn't be uploaded", 300), ("Delete", 900))])
        with self.assertRaisesRegex(PublishUncertain, "offered no Try again.*couldn't be uploaded"):
            run(Flows(device, lambda **e: None).wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertIn(("snapshot", "upload_error"), device.actions)
        self.assertIn(("snapshot", "upload_error_details"), device.actions)
        # Only the bar was tapped; nothing on the sheet. The sheet is closed with Back.
        self.assertEqual([a for a in device.actions if a[0] == "tap"], [("tap", (100.0, 300.0))])
        self.assertEqual(device.actions[-1][0], "key")
        self.assertLess(device.now(), 20)

    def test_an_upload_error_is_retried_once_with_facebooks_try_again_then_watched_anew(self):
        feed = lines(("facebook", 100), ("What's on your mind?", 200))
        uploading = lines(("facebook", 100), ("Uploading reel...", 300))
        device = FakeDevice([uploading,
                             lines(("facebook", 100), ("Upload error. See details", 300)),
                             lines(("Your reel couldn't be uploaded", 300), ("Try again", 800), ("Delete", 900))]
                            + [uploading] * 300 + [feed])
        events = []
        flows = Flows(device, lambda **e: events.append((device.now(), e)))
        run(flows.wait_published(PostItem("reel", "Clip"), 0.0))
        taps = [a for a in device.actions if a[0] == "tap"]
        self.assertEqual(taps, [("tap", (100.0, 300.0)), ("tap", (100.0, 800.0))])
        self.assertEqual(flows.upload_retries, 1)
        self.assertGreater(flows.upload_from, 0)
        # The new upload ran far past the first watch's 180 s: its time limits start at the Try again tap.
        self.assertGreater(device.now(), flows_module.PUBLISH_CONFIRM_TIMEOUT_S + 100)
        # A retried reel counts only once the profile shows it.
        self.assertFalse(flows.upload_seen)
        self.assertIn(("snapshot", "upload_retried"), device.actions)
        times = [0.0] + [t for t, e in events if e.get("event") == "upload"] + [device.now()]
        self.assertLess(max(b - a for a, b in zip(times, times[1:])), 2 * 60)

    def test_another_reels_error_beside_this_reels_upload_is_left_alone(self):
        """Philip Michael, December 2026: an older reel's "Upload error" showed beside this reel's Uploading
        bar. Its Try again was tapped and this reel, which uploaded fine, was marked unconfirmed."""
        both = lines(("facebook", 100), ("Uploading reel...", 300), ("Upload error. See details", 380))
        left = lines(("facebook", 100), ("What's on your mind?", 200), ("Upload error. See details", 300))
        device = FakeDevice([both] * 20 + [left])
        flows = Flows(device, lambda **e: None)
        run(flows.wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertFalse([a for a in device.actions if a[0] == "tap"])
        self.assertEqual(flows.upload_retries, 0)
        self.assertTrue(flows.upload_seen)

    def test_a_new_error_beyond_another_reels_is_this_reels(self):
        other = lines(("facebook", 100), ("Uploading reel...", 300), ("Upload error. See details", 380))
        ours = lines(("facebook", 100), ("Upload error. See details", 300), ("Upload error. See details", 380))
        device = FakeDevice([other, ours, lines(("We're unable to upload your reel", 800))])
        flows = Flows(device, lambda **e: None)
        with self.assertRaises(PublishUncertain):
            run(flows.wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertEqual(sum(a[0] == "tap" for a in device.actions), 1)  # its bar; no Try again offered

    def test_a_second_upload_error_after_try_again_is_uncertain(self):
        error = lines(("facebook", 100), ("Upload error. See details", 300))
        device = FakeDevice([error,
                             lines(("Your reel couldn't be uploaded", 300), ("Try again", 800)),
                             lines(("facebook", 100), ("Uploading reel...", 300)), error])
        flows = Flows(device, lambda **e: None)
        with self.assertRaisesRegex(PublishUncertain, "again after 1 tap on Facebook's Try again"):
            run(flows.wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertEqual(len([a for a in device.actions if a[0] == "tap"]), 2)

    def test_try_again_in_a_feed_post_is_never_taken_for_the_button(self):
        device = FakeDevice([lines(("facebook", 100), ("Upload error. See details", 300)),
                             lines(("facebook", 100), ("Never give up, try again tomorrow", 600))])
        with self.assertRaisesRegex(PublishUncertain, "offered no Try again"):
            run(Flows(device, lambda **e: None).wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertEqual(len([a for a in device.actions if a[0] == "tap"]), 1)

    def test_an_upload_facebook_keeps_retrying_is_watched_until_the_upload_limit(self):
        device = FakeDevice([lines(("facebook", 100), ("Uploading reel...", 300)),
                             lines(("facebook", 100), ("Upload error. Retrying...", 300))])
        events = []
        with self.assertRaisesRegex(PublishUncertain, "still showed 'Upload error. Retrying...'"):
            run(Flows(device, lambda **e: events.append((device.now(), e))).wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertGreater(device.now(), 880)
        self.assertEqual(device.actions.count(("snapshot", "upload_error")), 1)
        # The manager stops a runner silent for 12 minutes: the watch keeps logging.
        times = [0.0] + [t for t, e in events if e.get("event") == "upload"] + [device.now()]
        self.assertLess(max(b - a for a, b in zip(times, times[1:])), 2 * 60)

    def test_a_retried_upload_whose_bar_went_is_left_to_the_profile(self):
        feed = lines(("facebook", 100), ("What's on your mind?", 200))
        flows = Flows(FakeDevice([lines(("facebook", 100), ("Upload error. Retrying...", 300))] * 20 + [feed]),
                      lambda **e: None)
        run(flows.wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertFalse(flows.upload_seen)
        self.assertEqual(flows.upload_retry_bar, "Upload error. Retrying...")

    def test_a_stalled_reel_upload_restarts_facebook_once_then_the_profile_confirms_it(self):
        # Tonia Angela, December 2026: the bar sat at 0 % for 900 s; a fresh start of Facebook sent it in seconds.
        feed = lines(("facebook", 100), ("What's on your mind?", 200))
        uploading = lines(("facebook", 100), ("Uploading reel... Keep Facebook open.", 300))
        device = FakeDevice([uploading] * 140 + [uploading] * 5 + [feed])
        events = []
        flows = Flows(device, lambda **e: events.append(e))
        run(flows.wait_published(PostItem("reel", "Clip"), 0.0))
        restarts = [i for i, a in enumerate(device.actions) if a == ("restart_facebook",)]
        self.assertEqual(len(restarts), 1)
        self.assertEqual(flows.upload_restarts, 1)
        self.assertFalse([a for a in device.actions if a[0] in ("tap", "key")])  # nothing tapped on Facebook
        self.assertIn(("snapshot", "upload_stalled"), device.actions)
        self.assertIn(("snapshot", "upload_showing_after_restart"), device.actions)
        self.assertTrue(any(e.get("state") == "stalled" and e["seconds"] >= flows_module.UPLOAD_STALL_S
                            for e in events))
        # A restart leaves the proof to the profile, as after Facebook's Try again, timed from the restart.
        self.assertFalse(flows.upload_seen)
        self.assertFalse(flows.upload_pending)
        self.assertGreaterEqual(flows.upload_from, flows_module.UPLOAD_STALL_S)

    def test_a_reel_upload_within_the_stall_time_never_restarts_facebook(self):
        feed = lines(("facebook", 100), ("What's on your mind?", 200))
        device = FakeDevice([lines(("facebook", 100), ("Posting...", 300))] * 110 + [feed])  # about 200 s
        flows = Flows(device, lambda **e: None)
        run(flows.wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertNotIn(("restart_facebook",), device.actions)
        self.assertTrue(flows.upload_seen)

    def test_a_reel_upload_stalled_after_the_restart_too_stays_uncertain_and_pending(self):
        device = FakeDevice([lines(("facebook", 100), ("Posting...", 300))])
        flows = Flows(device, lambda **e: None)
        with self.assertRaisesRegex(PublishUncertain, "still showed its Posting bar"):
            run(flows.wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertEqual(device.actions.count(("restart_facebook",)), 1)
        self.assertTrue(flows.upload_pending)
        # The same upload limit as without a restart: the restart never makes the job longer.
        self.assertLess(device.now(), flows_module.UPLOAD_TIMEOUT_S + 30)

    def test_after_a_restart_a_bar_that_never_shows_again_is_left_to_the_profile(self):
        feed = lines(("facebook", 100), ("What's on your mind?", 200))
        uploading = lines(("facebook", 100), ("Posting...", 300))
        device = FakeDevice([uploading])
        restarted_at = []

        def restart():
            restarted_at.append(device.t)
            device.screens = [feed]  # Facebook comes back on its feed with no bar
            return "com.facebook.katana/.LoginActivity"
        device.restart_facebook = restart
        flows = Flows(device, lambda **e: None)
        run(flows.wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertEqual(len(restarted_at), 1)
        self.assertFalse(flows.upload_seen)
        self.assertGreater(device.now(), restarted_at[0] + flows_module.UPLOAD_NEVER_SEEN_S)
        # Not taken as gone the moment Facebook comes back up: the never-seen wait starts at the restart.
        self.assertGreater(device.now(), flows_module.UPLOAD_STALL_S + flows_module.UPLOAD_NEVER_SEEN_S)

    def test_a_phone_that_refuses_the_restart_keeps_watching_as_before(self):
        device = FakeDevice([lines(("facebook", 100), ("Posting...", 300))])

        def refuse():
            device.actions.append(("restart_facebook",))
            raise phone_device.PhoneError("Facebook could not be stopped")
        device.restart_facebook = refuse
        events = []
        flows = Flows(device, lambda **e: events.append(e))
        with self.assertRaises(PublishUncertain):
            run(flows.wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertEqual(device.actions.count(("restart_facebook",)), 1)
        self.assertIn("restart failed", [e.get("action") for e in events])
        self.assertGreater(device.now(), 880)

    def test_a_photo_upload_never_restarts_facebook(self):
        device = FakeDevice([lines(("facebook", 100), ("Posting... Keep Facebook open.", 300))])
        with self.assertRaises(PublishUncertain):
            run(Flows(device, lambda **e: None).wait_published(PostItem("photo", "Morning coffee test"), 0.0))
        self.assertNotIn(("restart_facebook",), device.actions)

    def test_facebooks_own_retrying_upload_is_not_restarted(self):
        device = FakeDevice([lines(("facebook", 100), ("Upload error. Retrying...", 300))])
        with self.assertRaises(PublishUncertain):
            run(Flows(device, lambda **e: None).wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertNotIn(("restart_facebook",), device.actions)

    def test_a_page_feed_with_stories_and_reels_tabs_counts_as_the_feed(self):
        # Facebook's fresh start on Charlene Pamela's Page, December 2026: no logo, no Create reel on screen.
        stories = lines(("What's on your mind?", 100), ("Stories", 185), ("Reels", 185), ("Really American", 615))
        flows = Flows(FakeDevice([lines(("Posting...", 300)), stories]), lambda **e: None)
        took = run(flows.wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertTrue(flows.upload_seen)
        self.assertLess(took, 40)
        unseen = FakeDevice([stories])
        run(Flows(unseen, lambda **e: None).wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertLess(unseen.now(), flows_module.UPLOAD_NEVER_SEEN_S + 10)

    def test_the_empty_page_composer_is_not_the_stories_feed(self):
        composer = lines(("Create post", 100), ("What's on your mind?", 400), ("Stories", 900), ("Reels", 900))
        self.assertFalse(flows_module.stories_feed(composer))

    def test_upload_error_bar_is_told_from_a_feed_post(self):
        self.assertTrue(screen.upload_failed([Line("Upload error. Retrying...", (300.0, 300.0))]))
        self.assertTrue(screen.upload_retrying([Line("Upload error. Retrying...", (300.0, 300.0))]))
        self.assertFalse(screen.upload_retrying([Line("Upload error. See details", (300.0, 300.0))]))
        self.assertFalse(screen.upload_failed([Line("Upload error stories from creators this week and more", (300.0, 300.0))]))
        self.assertFalse(screen.upload_failed([Line("Uploading reel...", (300.0, 300.0))]))

    def test_feed_post_mentioning_posting_is_not_the_upload_bar(self):
        device = FakeDevice([lines(("facebook", 100), ("Posting this photo from my trip to the mountains last week", 500))])
        took = run(Flows(device, lambda **e: None).wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertLess(took, 65)

    def test_feed_without_the_prompt_in_view_confirms_a_reel(self):
        device = FakeDevice([lines(("facebook", 100), ("Create story", 400))])
        took = run(Flows(device, lambda **e: None).wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertGreater(took, 60)
        self.assertLess(took, 65)

    def test_profile_after_create_reel_confirms_a_reel(self):
        device = FakeDevice([lines(("66K followers · 16 following", 640), ("Create reel", 800))])
        took = run(Flows(device, lambda **e: None).wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertGreater(took, 60)
        self.assertLess(took, 65)

    def test_reels_tab_after_create_reel_confirms_a_reel(self):
        device = FakeDevice([lines(("Reels", 200), ("Create reel", 520))])
        took = run(Flows(device, lambda **e: None).wait_published(PostItem("reel", "Clip"), 0.0))
        self.assertLess(took, 65)

    def test_create_reel_with_share_now_still_up_is_not_confirmed(self):
        device = FakeDevice([lines(("Create reel", 520), ("Share now", 1200))])
        with self.assertRaises(PublishUncertain):
            run(Flows(device, lambda **e: None).wait_published(PostItem("reel", "Clip"), 0.0))

    def test_profile_does_not_confirm_a_photo(self):
        device = FakeDevice([lines(("66K followers · 16 following", 640))])
        with self.assertRaises(PublishUncertain):
            run(Flows(device, lambda **e: None).wait_published(PostItem("photo", "Morning coffee test"), 0.0))

    def test_no_home_tab_found_keeps_swiping(self):
        device = FakeDevice([lines(("facebook", 100)), lines(("facebook", 100)),
                             lines(("facebook", 100), ("What's on your mind?", 200))])
        run(Flows(device, lambda **e: None).discard_until_feed())
        # Each pass: one flick to bring the tab bar back (twice at most), then the two swipes to the top.
        self.assertEqual([action[0] for action in device.actions], ["swipe"] * 6)

    def test_page_profile_opens_on_its_all_tab(self):
        feed = lines(("What's on your mind?", 300))
        device = FakeDevice([feed, feed, lines(("All", 1100), ("Photos", 1100))])
        run(Flows(device, lambda **e: None).open_profile())
        self.assertIn(("tap", (100.0, 1100.0)), device.actions)

    def test_profile_picture_is_tapped_only_once_the_composer_stops_moving(self):
        device = FakeDevice([lines(("What's on your mind?", 500)), lines(("What's on your mind?", 380)),
                             lines(("What's on your mind?", 300)), lines(("What's on your mind?", 302)),
                             lines(("Posts", 900))])
        run(Flows(device, lambda **e: None).open_profile())
        taps = [action[1] for action in device.actions if action[0] == "tap"]
        self.assertEqual(taps[0], (device.pt(77, 0)[0], 302.0))

    def test_a_feed_that_never_stops_is_not_tapped(self):
        device = FakeDevice([lines(("What's on your mind?", 300 + 100 * i)) for i in range(8)])
        with self.assertRaises(StepFailed):
            run(Flows(device, lambda **e: None).open_profile())
        self.assertFalse(any(action[0] == "tap" for action in device.actions))
        self.assertTrue(any(action[0] == "snapshot" for action in device.actions))

    def test_a_profile_tap_that_opens_create_story_is_closed_and_tapped_again(self):
        feed = lines(("What's on your mind?", 300))
        story = lines(("Create story", 90), ("Text", 200), ("Gallery", 260), ("No photos on this device", 830))
        # Back leaves the feed a little scrolled, the top bar over the composer: Home before the next tap.
        covered = lines(("facebook", 50), ("Create story", 250), ("Create reel", 400))
        top = lines(("facebook", 50), ("What's on your mind?", 300))
        device = FakeDevice([feed, feed, story, covered, top, top, top, lines(("Posts", 900))])
        device.icons["home_tab"] = (60.0, 1204.0)
        events = []
        run(Flows(device, lambda **e: events.append(e)).open_profile())
        self.assertIn(("key", flows_module.KEY_BACK), device.actions)
        self.assertIn(("snapshot", "profile_tap_missed_1"), device.actions)
        self.assertIn({"event": "profile_tap_missed", "screen": "Create story", "attempt": 1}, events)
        self.assertIn({"event": "feed", "action": "tap Home", "attempt": 1}, events)
        self.assertEqual(device.actions[-1], ("tap", (100.0, 900.0)))

    def test_a_profile_tap_that_keeps_opening_create_reel_fails(self):
        top = lines(("facebook", 50), ("What's on your mind?", 300))
        reel = lines(("Create reel", 90), ("Camera", 200), ("Gallery", 260))
        device = FakeDevice([top, top, reel, top, top, top, reel, top, top, top, reel])
        with self.assertRaises(StepFailed) as failed:
            run(Flows(device, lambda **e: None).open_profile())
        self.assertIn("Create reel instead, 3 times", str(failed.exception))
        self.assertEqual(sum(action == ("key", flows_module.KEY_BACK) for action in device.actions), 3)

    def test_a_profile_tap_that_does_nothing_is_tapped_again_not_swiped_on_the_feed(self):
        # Pixel 7 Pro: a tap on a feed still moving only stops it; the feed stays. Before, the tab search
        # then swiped the home feed for a Posts tab and failed.
        top = lines(("facebook", 50), ("What's on your mind?", 300))
        device = FakeDevice([top] * 12 + [lines(("Posts", 900))])
        events = []
        run(Flows(device, lambda **e: events.append(e)).open_profile())
        self.assertIn({"event": "profile_tap_missed", "screen": "the feed", "attempt": 1}, events)
        self.assertNotIn(("key", flows_module.KEY_BACK), device.actions)
        self.assertFalse([a for a in device.actions if a[0] == "swipe"])
        self.assertEqual(device.actions[-1], ("tap", (100.0, 900.0)))

    def test_a_feed_with_its_bars_hidden_is_flicked_and_sent_home_not_backed_out_of(self):
        # Pixel 7 Pro: a feed scrolled down shows no "facebook" bar and no composer, only posts.
        scrolled = lines(("Houston Chronicle", 300), ("Follow", 300), ("The FAA said", 340))
        top = lines(("facebook", 50), ("What's on your mind?", 300))
        device = FakeDevice([scrolled] * 41 + [top])
        device.icons["home_tab"] = (60.0, 1204.0)
        events = []
        run(Flows(device, lambda **e: events.append(e)).discard_until_feed())
        self.assertNotIn(("key", flows_module.KEY_BACK), device.actions)
        self.assertIn({"event": "feed", "action": "tap Home", "attempt": 1, "after": "hidden tab bar"}, events)
        self.assertIn(("tap", (60.0, 1204.0)), device.actions)

    def test_a_page_profile_with_its_create_reel_button_is_not_a_missed_tap(self):
        feed = lines(("What's on your mind?", 300))
        page = lines(("0 followers", 200), ("Create reel", 400), ("All", 500), ("Photos", 500), ("Gallery", 900))
        device = FakeDevice([feed, feed, page])
        run(Flows(device, lambda **e: None).open_profile())
        self.assertNotIn(("key", flows_module.KEY_BACK), device.actions)
        self.assertEqual(device.actions[-1], ("tap", (100.0, 500.0)))

    def test_profile_scrolls_past_promo_cards_to_its_tabs(self):
        device = ProfileWithCards(swipes_to_tabs=3)
        run(Flows(device, lambda **e: None).open_profile())
        self.assertEqual(sum(action[0] == "swipe" for action in device.actions), 3)
        self.assertEqual(device.actions[-1], ("tap", (100.0, 900.0)))

    def test_profile_without_tabs_fails_after_its_scrolls(self):
        device = ProfileWithCards(swipes_to_tabs=None)
        with self.assertRaises(StepFailed):
            run(Flows(device, lambda **e: None).open_profile())
        self.assertEqual(sum(action[0] == "swipe" for action in device.actions), 6)
        self.assertTrue(any(action[0] == "snapshot" and action[1].startswith("fail_profile")
                            for action in device.actions))

    def test_page_photo_composer_goes_straight_to_post(self):
        device = FakeDevice([lines(("Create post", 50), ("POST", 60), ("court", 300))])
        order = []
        original = device.tap

        async def tap(point):
            order.append(("tap", point))
            await original(point)
        device.tap = tap
        run(Flows(device, lambda **e: None).publish(lambda: order.append("recorded")))
        self.assertEqual(order, ["recorded", ("tap", (100.0, 60.0))])

    def test_settings_with_a_post_button_publishes_with_it(self):
        settings = lines(("New post", 90), ("Post audience", 820), ("Post", 1210))
        device = FakeDevice([lines(("Next", 50)), settings])
        order = []
        run(Flows(device, lambda **e: None).publish(lambda: order.append("recorded")))
        self.assertEqual(device.actions[-1], ("tap", (100.0, 1210.0)))
        self.assertEqual(order, ["recorded"])

    def test_next_from_the_post_composer_to_new_reel_shares_from_there(self):
        new_reel = lines(("New reel", 90), ("Who can see this reel?", 870), ("Share now", 1200))
        device = FakeDevice([lines(("New post", 90), ("Next", 90)), new_reel])
        order = []
        run(Flows(device, lambda **e: None).publish(lambda: order.append("recorded")))
        self.assertEqual(device.actions[-1], ("tap", (100.0, 1200.0)))
        self.assertEqual(order, ["recorded"])

    def test_a_keyboard_escape_leaves_up_is_closed_with_back_before_share_now(self):
        # A long caption with the keyboard still up hides Share now on "New reel".
        new_reel = lines(("New reel", 90), ("Share now", 1200))
        device = FakeDevice([new_reel])
        device.keyboard = [True, True]  # still shown after Escape
        run(Flows(device, lambda **e: None).publish(lambda: None))
        keys = [a[1] for a in device.actions if a[0] == "key"]
        self.assertEqual(keys, [phone_device.KEY_ESCAPE, phone_device.KEY_BACK])
        self.assertEqual(device.actions[-1], ("tap", (100.0, 1200.0)))

    def test_no_back_is_sent_when_the_keyboard_is_already_closed(self):
        device = FakeDevice([lines(("New reel", 90), ("Share now", 1200))])
        device.keyboard = [True, False]  # Escape closed it
        run(Flows(device, lambda **e: None).publish(lambda: None))
        self.assertEqual([a[1] for a in device.actions if a[0] == "key"], [phone_device.KEY_ESCAPE])

    @staticmethod
    def frame(colour):
        return np.full((1280, 576, 3), colour, dtype=np.uint8)

    def test_greyed_out_button_is_waited_for_before_the_tap(self):
        device = FakeDevice([lines(("Share now", 1200))])
        grey, blue = self.frame((232, 227, 226)), self.frame((255, 101, 8))
        device.images = [grey] * 5 + [blue]  # three scrolls, then two plain waits
        order = []
        run(Flows(device, lambda **e: None).publish(lambda: order.append(device.t)))
        self.assertEqual(len([a for a in device.actions if a[0] == "swipe"]), 3)
        self.assertGreaterEqual(order[0], 6)
        self.assertEqual(device.actions[-1], ("tap", (100.0, 1200.0)))

    def test_grey_share_now_turns_blue_after_the_settings_list_is_scrolled(self):
        settings = lines(("Reel Settings", 90), ("Location", 410), ("Share now", 1200))
        device = FakeDevice([lines(("Share now", 1200)), settings])
        device.images = [self.frame((232, 227, 226)), self.frame((255, 101, 8))]
        order = []
        run(Flows(device, lambda **e: None).publish(lambda: order.append("recorded")))
        swipes = [a for a in device.actions if a[0] == "swipe"]
        self.assertEqual(len(swipes), 1)
        self.assertGreater(swipes[0][1][1], swipes[0][2][1])  # finger moves up: the list scrolls down
        self.assertEqual(device.actions[-1], ("tap", (100.0, 1200.0)))
        self.assertEqual(order, ["recorded"])

    def test_share_now_under_a_toast_is_tapped_only_once_the_toast_is_gone(self):
        toast = lines(("Reel Settings", 90), ("All videos will now be posted as reels and", 1180), ("Learn more", 1190))
        device = FakeDevice([lines(("Share now", 1200)), toast, toast, lines(("Share now", 1205))])
        device.images = [self.frame((40, 40, 40)), self.frame((255, 101, 8))]  # the toast is dark, not grey
        taps_before = []
        run(Flows(device, lambda **e: None).publish(lambda: taps_before.append(
            [a for a in device.actions if a[0] == "tap"])))
        self.assertEqual(taps_before, [[]])
        self.assertEqual(device.actions[-1], ("tap", (100.0, 1205.0)))

    def test_share_now_that_stays_covered_fails_without_a_tap(self):
        toast = lines(("Reel Settings", 90), ("All videos will now be posted as reels and", 1180))
        device = FakeDevice([lines(("Share now", 1200)), toast])
        recorded = []
        with self.assertRaises(StepFailed):
            run(Flows(device, lambda **e: None).publish(lambda: recorded.append(True)))
        self.assertEqual(recorded, [])
        self.assertNotIn("tap", [a[0] for a in device.actions])

    def test_button_that_stays_grey_fails_without_a_tap(self):
        device = FakeDevice([lines(("Share now", 1200))])
        device.images = [self.frame((232, 227, 226))]
        recorded = []
        with self.assertRaises(StepFailed):
            run(Flows(device, lambda **e: None).publish(lambda: recorded.append(True)))
        self.assertEqual(recorded, [])
        self.assertNotIn(("tap", (100.0, 1200.0)), device.actions)

    def test_label_on_a_white_screen_is_not_treated_as_disabled(self):
        device = FakeDevice([lines(("POST", 60))])
        device.images = [self.frame((255, 255, 255))]
        run(Flows(device, lambda **e: None).publish(lambda: None))
        self.assertEqual(device.actions[-1], ("tap", (100.0, 60.0)))

    def test_unfinished_reel_prompt_is_discarded_then_the_video_picked(self):
        dialog = lines(("Gallery", 280), ("Continue editing your last reel?", 500), ("CONTINUE EDITING", 640), ("DISCARD", 800))
        device = FakeDevice([dialog, lines(("Gallery", 280)), lines(("→ Next", 1130)), lines(("Describe your reel", 300))])
        run(Flows(device, lambda **e: None)._pick_reel())
        taps = [a[1] for a in device.actions if a[0] == "tap"]
        offset = device.pt(68, 394)
        self.assertEqual(taps, [(100.0, 800.0), (100.0 + offset[0], 280.0 + offset[1]), (100.0, 1130.0)])

    def test_picker_without_a_gallery_title_picks_the_cell_under_the_recents_chip(self):
        picker = lines(("Create reel", 105), ("Music", 228), ("Drafts", 228), ("Recents", 283), ("Videos", 283))
        device = FakeDevice([picker, lines(("Next", 1208)), lines(("Describe your reel", 300))])
        run(Flows(device, lambda **e: None)._pick_reel())
        taps = [a[1] for a in device.actions if a[0] == "tap"]
        offset = device.pt(75, 290)
        self.assertEqual(taps, [(100.0 + offset[0], 283.0 + offset[1]), (100.0, 1208.0)])

    def test_reel_editor_next_is_tapped_again_when_the_editor_stays(self):
        editor = lines(("Add audio", 90), ("Discover suggestions", 108), ("Next", 1208))
        device = FakeDevice([lines(("Gallery", 280)), lines(("Next", 1208))] + [editor] * 13
                            + [lines(("Describe your reel", 300))])
        run(Flows(device, lambda **e: None)._pick_reel())
        taps = [a[1] for a in device.actions if a[0] == "tap"]
        self.assertEqual(taps[1:], [(100.0, 1208.0), (100.0, 1208.0)])
        self.assertNotIn("snapshot", [a[0] for a in device.actions])

    def test_reel_editor_next_is_not_taken_from_a_caption_in_the_video(self):
        editor = lines(("Add audio", 90), ("HOT NEWS", 420), ("What does the next", 490), ("Next", 1208))
        device = FakeDevice([lines(("Gallery", 280)), editor, lines(("Describe your reel", 300))])
        run(Flows(device, lambda **e: None)._pick_reel())
        taps = [a[1] for a in device.actions if a[0] == "tap"]
        self.assertEqual(taps[1:], [(100.0, 1208.0)])

    def test_reel_editor_that_never_advances_fails_after_three_taps(self):
        device = FakeDevice([lines(("Gallery", 280)), lines(("Add audio", 90), ("Next", 1208))])
        with self.assertRaises(StepFailed):
            run(Flows(device, lambda **e: None)._pick_reel())
        taps = [a[1] for a in device.actions if a[0] == "tap"]
        self.assertEqual(taps.count((100.0, 1208.0)), 3)

    def test_reel_picker_answers_the_camera_roll_consent(self):
        consent = lines(("Create reel", 90), ("Allow access to your camera roll", 600), ("Allow access", 680))
        device = FakeDevice([consent, lines(("Gallery", 280)), lines(("→ Next", 1130)), lines(("Describe your reel", 300))])
        events = []
        run(Flows(device, lambda **e: events.append(e))._pick_reel())
        taps = [a[1] for a in device.actions if a[0] == "tap"]
        offset = device.pt(68, 394)
        self.assertEqual(taps[:3], [(100.0, 680.0), (100.0 + offset[0], 280.0 + offset[1]), (100.0, 1130.0)])
        self.assertTrue(any(e.get("kind") == "camera roll consent" for e in events))

    def test_reel_picker_with_selected_media_taps_the_video_after_view_all_media(self):
        grid = lines(("Gallery", 274), ("You've allowed access to select media", 340), ("View all", 541), ("media", 565))
        for screens in ([grid], [lines(("Gallery", 274), ("You've allowed access to select media", 340)), grid]):
            with self.subTest(tile_read_late=len(screens) == 2):
                device = FakeDevice([*screens, lines(("→ Next", 1130)), lines(("Describe your reel", 300))])
                run(Flows(device, lambda **e: None)._pick_reel())
                taps = [a[1] for a in device.actions if a[0] == "tap"]
                self.assertEqual(taps[0], (100.0 + device.pt(360, 0)[0], 541.0))

    def test_reel_picker_without_the_tile_still_taps_the_first_cell(self):
        device = FakeDevice([lines(("Gallery", 280)), lines(("→ Next", 1130)),
                             lines(("Describe your reel", 300))])
        run(Flows(device, lambda **e: None)._pick_reel())
        offset = device.pt(68, 394)
        self.assertEqual([a[1] for a in device.actions if a[0] == "tap"][0], (100.0 + offset[0], 280.0 + offset[1]))

    def test_reel_picker_that_ignores_the_video_tap_has_it_tapped_once_more(self):
        picker = lines(("Create reel", 90), ("Gallery", 280), ("Select multiple", 270))
        device = FakeDevice([picker] * 14 + [lines(("→ Next", 1130)), lines(("Describe your reel", 300))])
        events = []
        run(Flows(device, lambda **e: events.append(e))._pick_reel())
        offset = device.pt(68, 394)
        cell = (100.0 + offset[0], 280.0 + offset[1])
        self.assertEqual([a[1] for a in device.actions if a[0] == "tap"], [cell, cell, (100.0, 1130.0)])
        self.assertTrue(any(e.get("step") == "reel picker" and e.get("event") == "retry" for e in events))

    def test_reel_picker_that_keeps_ignoring_the_video_fails_after_one_retap(self):
        device = FakeDevice([lines(("Create reel", 90), ("Gallery", 280), ("Select multiple", 270))])
        with self.assertRaises(StepFailed) as failed:
            run(Flows(device, lambda **e: None)._pick_reel())
        self.assertIn("no step-forward button", str(failed.exception))
        offset = device.pt(68, 394)
        self.assertEqual([a[1] for a in device.actions if a[0] == "tap"], [(100.0 + offset[0], 280.0 + offset[1])] * 2)

    def test_reel_picker_that_keeps_asking_for_the_camera_roll_fails(self):
        consent = lines(("Create reel", 90), ("Allow access to your camera roll", 600), ("Allow access", 680))
        device = FakeDevice([consent])
        with self.assertRaises(StepFailed) as failed:
            run(Flows(device, lambda **e: None)._pick_reel())
        self.assertIn("camera roll access", str(failed.exception))
        self.assertEqual([a[1] for a in device.actions if a[0] == "tap"], [(100.0, 680.0)] * 2)

    def test_unfinished_reel_prompt_appearing_after_the_tap_is_discarded(self):
        dialog = lines(("Gallery", 280), ("Continue editing your last reel?", 500), ("DISCARD", 800))
        device = FakeDevice([lines(("Gallery", 280)), dialog, lines(("Gallery", 280)), lines(("→ Next", 1130)),
                             lines(("Describe your reel", 300))])
        run(Flows(device, lambda **e: None)._pick_reel())
        self.assertIn(("tap", (100.0, 800.0)), device.actions)
        self.assertEqual(device.actions[-1], ("tap", (100.0, 1130.0)))

    def test_leaving_clears_the_unfinished_reel_prompt(self):
        dialog = lines(("Create reel", 90), ("Continue editing your last reel?", 500), ("DISCARD", 800))
        device = FakeDevice([dialog, lines(("facebook", 100), ("What's on your mind?", 200))])
        run(Flows(device, lambda **e: None).discard_until_feed())
        self.assertIn(("tap", (100.0, 800.0)), device.actions)

    def test_video_that_opens_a_plain_post_is_not_posted(self):
        device = FakeDevice([lines(("Say something about this video...", 300), ("POST", 60))])
        flows = Flows(device, lambda **e: None)

        async def gallery():
            return (100.0, 200.0)
        with patch.object(flows, "open_gallery", gallery), self.assertRaises(StepFailed):
            run(flows._compose_from_gallery())
        self.assertNotIn(("tap", (100.0, 60.0)), device.actions)

    def test_a_gallery_tap_that_opened_nothing_is_tapped_again(self):
        picker = lines(("New post", 100), ("Gallery", 200), ("Select multiple", 200))
        composer = lines(("What's on your mind?", 300))

        class SlowGrid(FakeDevice):
            """The grid ignores the first tap, as one that lands while thumbnails still load."""
            async def tap(self, point):
                await super().tap(point)
                if sum(a[0] == "tap" for a in self.actions) == 2:
                    self.screens = [composer]

        device = SlowGrid([picker])
        flows = Flows(device, lambda **e: None)

        async def gallery():
            return (100.0, 200.0)
        with patch.object(flows, "open_gallery", gallery):
            run(flows._compose_from_gallery())
        taps = [a[1] for a in device.actions if a[0] == "tap"]
        self.assertEqual(len(taps), 2)
        self.assertEqual(taps[0], taps[1])
        self.assertNotIn("snapshot", [a[0] for a in device.actions])

    def test_a_gallery_that_never_opens_the_post_fails_after_its_taps(self):
        device = FakeDevice([lines(("New post", 100), ("Gallery", 200), ("Select multiple", 200))])
        flows = Flows(device, lambda **e: None)

        async def gallery():
            return (100.0, 200.0)
        with patch.object(flows, "open_gallery", gallery), self.assertRaises(StepFailed):
            run(flows._compose_from_gallery())
        self.assertEqual(sum(a[0] == "tap" for a in device.actions), 3)
        self.assertEqual(sum(a[0] == "snapshot" for a in device.actions), 1)

    def test_video_that_opens_a_plain_post_goes_through_create_reel(self):
        feed = lines(("facebook", 100), ("What's on your mind?", 300))
        device = FakeDevice([feed, feed, feed, feed, lines(("All", 1100), ("Create reel", 800)),
                             lines(("Gallery", 280)), lines(("→ Next", 1130)), lines(("Describe your reel", 300)),
                             lines(("Describe your reel", 300)), lines(("Morning coffee test", 300))])
        flows = Flows(device, lambda **e: None)

        async def plain():
            raise NotAReel("plain video")
        with patch.object(flows, "_compose_from_gallery", plain):
            run(flows.start_post(PostItem("reel", "Morning coffee test")))
        taps = [action[1] for action in device.actions if action[0] == "tap"]
        offset = device.pt(68, 394)
        self.assertEqual(taps[1:4], [(100.0, 800.0), (100.0 + offset[0], 280.0 + offset[1]), (100.0, 1130.0)])
        self.assertIn(("paste", "Morning coffee test"), device.actions)

    def test_reel_goes_through_the_plus_menu(self):
        feed = lines(("facebook", 100), ("What's on your mind?", 300))
        device = FakeDevice([feed, lines(("Create story", 530), ("Post", 158), ("Story", 229), ("B Reel", 297), ("Live", 369)),
                             lines(("Gallery", 280)), lines(("→ Next", 1130)), lines(("Describe your reel", 300)),
                             lines(("Describe your reel", 300)), lines(("Morning coffee test", 300))])
        device.icons["create"] = (426.0, 90.0)
        flows = Flows(device, lambda **e: None)
        with patch.object(flows, "_compose_from_gallery") as gallery:
            run(flows.start_post(PostItem("reel", "Morning coffee test")))
        gallery.assert_not_called()
        taps = [action[1] for action in device.actions if action[0] == "tap"]
        offset = device.pt(68, 394)
        self.assertEqual(taps[:4], [(426.0, 90.0), (100.0, 297.0), (100.0 + offset[0], 280.0 + offset[1]), (100.0, 1130.0)])

    def test_reel_through_a_round_plus_in_the_top_bar(self):
        feed = lines(("facebook", 100), ("What's on your mind?", 300))
        device = FakeDevice([feed, lines(("Create story", 530), ("Post", 158), ("Story", 229), ("B Reel", 297), ("Live", 369))])
        device.icons["create_round"] = (428.0, 92.0)
        self.assertTrue(run(Flows(device, lambda **e: None)._reel_from_create_menu()))
        taps = [action[1] for action in device.actions if action[0] == "tap"]
        self.assertEqual(taps, [(428.0, 92.0), (100.0, 297.0)])

    def test_a_plus_found_once_the_screen_settles_is_used(self):
        class SlidingBar(FakeDevice):
            """The top bar slides back in: the + shows only after the screen settles."""
            async def settle(self, quiet=0.6, timeout=5.0):
                await super().settle(quiet, timeout)
                self.icons["create"] = (428.0, 92.0)

        device = SlidingBar([lines(("facebook", 100)), lines(("Story", 229), ("B Reel", 297), ("Live", 369))])
        self.assertTrue(run(Flows(device, lambda **e: None)._reel_from_create_menu()))
        self.assertEqual([a[1] for a in device.actions if a[0] == "tap"][0], (428.0, 92.0))

    def test_a_round_plus_below_the_top_bar_is_not_the_create_button(self):
        device = FakeDevice([lines(("facebook", 100), ("What's on your mind?", 300))])
        device.icons["create_round"] = (30.0, 489.0)
        self.assertFalse(run(Flows(device, lambda **e: None)._reel_from_create_menu()))
        self.assertEqual([a[0] for a in device.actions], ["snapshot"])  # the feed, kept to show the miss

    def test_reel_without_the_plus_button_takes_the_old_route(self):
        device = FakeDevice([lines(("facebook", 100), ("What's on your mind?", 300))])
        flows = Flows(device, lambda **e: None)

        async def nothing(*_):
            return None
        with patch.object(flows, "_compose_from_gallery", nothing) as gallery, patch.object(flows, "write_caption", nothing):
            run(flows.start_post(PostItem("reel", "Clip")))
        self.assertEqual([a[0] for a in device.actions], ["snapshot"])  # the feed, kept to show the miss

    def test_plus_menu_without_reel_is_closed_and_the_old_route_taken(self):
        feed = lines(("facebook", 100), ("What's on your mind?", 300))
        device = FakeDevice([feed, lines(("Story", 229), ("Reels for you", 700)), feed])
        device.icons["create"] = (426.0, 90.0)
        flows = Flows(device, lambda **e: None)
        routes = []

        async def gallery():
            routes.append("gallery")

        async def nothing(*_):
            return None
        with patch.object(flows, "_compose_from_gallery", gallery), patch.object(flows, "write_caption", nothing):
            run(flows.start_post(PostItem("reel", "Clip")))
        self.assertEqual(routes, ["gallery"])
        self.assertIn(("key", phone_device.KEY_BACK), device.actions)

    def test_photo_does_not_use_the_plus_menu(self):
        device = FakeDevice([lines(("facebook", 100), ("What's on your mind?", 300))])
        device.icons["create"] = (426.0, 90.0)
        flows = Flows(device, lambda **e: None)

        async def nothing(*_):
            return None
        with patch.object(flows, "_compose_from_gallery", nothing), patch.object(flows, "write_caption", nothing):
            run(flows.start_post(PostItem("photo", "Clip")))
        self.assertEqual(device.actions, [])

    def test_a_caption_paste_that_went_nowhere_is_pasted_once_more(self):
        empty = lines(("New post", 90), ("What's on your mind?", 334))
        filled = lines(("New post", 90), ("Long caption text", 334))

        class LateFocus(FakeDevice):
            """The field takes the second tap only, as one tapped before the composer was ready."""
            async def paste(self, text):
                await super().paste(text)
                self.screens = [filled] if sum(a[0] == "paste" for a in self.actions) == 2 else [empty]

        device = LateFocus([empty])
        caption = "Long caption text\nwith a second line"
        run(Flows(device, lambda **e: None).write_caption(PostItem("photo", caption)))
        self.assertEqual([a for a in device.actions if a[0] == "paste"], [("paste", caption)] * 2)

    def test_a_filled_caption_is_not_pasted_again(self):
        device = FakeDevice([lines(("What's on your mind?", 334)), lines(("Long caption text", 334))])
        device.keyboard = [True]
        run(Flows(device, lambda **e: None).write_caption(PostItem("photo", "Long caption text\nline two")))
        self.assertEqual(sum(a[0] == "paste" for a in device.actions), 1)

    def test_a_caption_field_that_never_fills_fails_after_two_pastes(self):
        device = FakeDevice([lines(("What's on your mind?", 334))])
        with self.assertRaises(StepFailed):
            run(Flows(device, lambda **e: None).write_caption(PostItem("photo", "Long caption text\nline two")))
        self.assertEqual(sum(a[0] == "paste" for a in device.actions), 2)

    def test_caption_on_its_own_screen_is_confirmed_with_done(self):
        device = FakeDevice([lines(("What's on your mind?", 300)),
                             lines(("Add text", 90), ("Done", 90), ("Morning coffee test", 170))])
        run(Flows(device, lambda **e: None).write_caption(PostItem("photo", "Morning coffee test")))
        self.assertEqual(device.actions[-1], ("tap", (100.0, 90.0)))

    def test_create_reel_scrolls_up_to_find_the_button(self):
        device = FakeDevice([lines(("What's on your mind?", 300)), lines(("What's on your mind?", 300)),
                             lines(("All", 200)), lines(("All", 900)),
                             lines(("Create reel", 800)), lines(("Gallery", 280)), lines(("→ Next", 1130)),
                             lines(("Describe your reel", 300))])
        run(Flows(device, lambda **e: None)._compose_from_create_reel())
        self.assertIn(("tap", (100.0, 800.0)), device.actions)
        self.assertEqual(len([a for a in device.actions if a[0] == "swipe"]), 2)

    def test_create_reel_below_a_new_pages_setup_card_is_found_scrolling_down(self):
        feed = lines(("What's on your mind?", 300))
        header = lines(("DailyScope USA", 520), ("0 followers · 0 following", 557), ("Finish setting up your Page", 810))
        device = FakeDevice([feed, feed, header, header, lines(("Create reel", 900)), lines(("Gallery", 280)),
                             lines(("→ Next", 1130)), lines(("Describe your reel", 300))])
        run(Flows(device, lambda **e: None)._compose_from_create_reel())
        swipes = [a for a in device.actions if a[0] == "swipe"]
        self.assertEqual(len(swipes), 2)
        self.assertTrue(all(start[1] > end[1] for _, start, end in swipes))  # finger up: the page moves down
        self.assertIn(("tap", (100.0, 900.0)), device.actions)

    def test_composer_opened_by_picking_is_not_skipped_with_its_next(self):
        composer = lines(("New post", 90), ("What's on your mind?", 300), ("Next", 1190))
        for screens in ([composer], [lines(("New post", 90), ("Next", 1190)), composer]):
            with self.subTest(screens=len(screens)):
                device = FakeDevice(screens)
                flows = Flows(device, lambda **e: None)

                async def gallery():
                    return (100.0, 200.0)
                with patch.object(flows, "open_gallery", gallery):
                    run(flows._compose_from_gallery())
                self.assertNotIn(("tap", (100.0, 1190.0)), device.actions)

    def test_a_composer_whose_caption_field_draws_late_is_waited_for_not_skipped(self):
        """profile_071, December 2026: "New post" with Next drew its caption field over 2 s later; Next was
        tapped and the job landed on Post settings with no caption."""
        bare = lines(("New post", 90), ("Next", 1190))
        composer = lines(("New post", 90), ("What's on your mind?", 300), ("Next", 1190))
        device = FakeDevice([bare] * 12 + [composer])
        events = []
        flows = Flows(device, lambda **e: events.append(e))

        async def gallery():
            return (100.0, 200.0)
        with patch.object(flows, "open_gallery", gallery):
            run(flows._compose_from_gallery())
        self.assertNotIn(("tap", (100.0, 1190.0)), device.actions)
        self.assertEqual(len([a for a in device.actions if a[0] == "tap"]), 1)  # the gallery cell only
        self.assertIn("Next is the composer's, not the picker's", [e.get("reason") for e in events])

    # profile_071's New post composer as OCR read it on the phone (December 2026): the hint split in two.
    SPLIT_COMPOSER = [Line("X", (40.0, 99.0)), Line("New post", (288.0, 99.0)), Line("Next", (509.0, 93.0)),
                      Line("Polonn Tessa", (190.0, 189.0)), Line("Music", (86.0, 282.0)),
                      Line("Tag/collaborate", (249.0, 282.0)), Line("What's on", (60.0, 363.0)),
                      Line("your mind?", (175.0, 364.0)), Line("Add media", (108.0, 485.0)),
                      Line("Public", (86.0, 1207.0))]

    def test_a_caption_hint_split_in_two_is_recognised_and_next_left_alone(self):
        device = FakeDevice([self.SPLIT_COMPOSER])
        flows = Flows(device, lambda **e: None)

        async def gallery():
            return (100.0, 200.0)
        with patch.object(flows, "open_gallery", gallery):
            run(flows._compose_from_gallery())
        self.assertNotIn(("tap", (509.0, 93.0)), device.actions)
        self.assertFalse(any(a[0] == "snapshot" for a in device.actions))

    def test_a_split_caption_hint_is_tapped_and_pasted_into(self):
        written = [Line("New post", (288.0, 99.0)), Line("Next", (509.0, 93.0)), Line("hello", (60.0, 363.0))]
        device = FakeDevice([self.SPLIT_COMPOSER, written])
        flows = Flows(device, lambda **e: None)
        run(flows.write_caption(PostItem("photo", "hello")))
        self.assertEqual([a for a in device.actions if a[0] == "tap"][0], ("tap", (60.0, 363.0)))
        self.assertIn(("paste", "hello"), device.actions)
        self.assertFalse(any(a[0] == "snapshot" for a in device.actions))

    def test_rows_are_joined_left_to_right_only_within_their_row(self):
        found = [Line("your mind?", (175.0, 364.0)), Line("Music", (86.0, 282.0)), Line("What's on", (60.0, 363.0)),
                 Line("Location", (400.0, 282.0)), Line("Public", (86.0, 1207.0))]
        self.assertEqual(sorted(line.text for line in screen.joined_rows(found, 10)),
                         ["Music Location", "What's on your mind?"])

    def test_a_composer_that_never_shows_its_caption_fails_without_tapping_next(self):
        device = FakeDevice([lines(("New post", 90), ("Next", 1190))])
        flows = Flows(device, lambda **e: None)

        async def gallery():
            return (100.0, 200.0)
        with patch.object(flows, "open_gallery", gallery), self.assertRaisesRegex(StepFailed, "composer with media"):
            run(flows._compose_from_gallery())
        self.assertNotIn(("tap", (100.0, 1190.0)), device.actions)

    def test_post_settings_before_the_caption_is_backed_out_of(self):
        settings = lines(("← Post settings", 90), ("SHARE", 90), ("Post audience", 200))
        composer = lines(("New post", 90), ("What's on your mind?", 300), ("Next", 1190))

        class BackToComposer(FakeDevice):
            async def key(self, code):
                await super().key(code)
                if code == flows_module.KEY_BACK:
                    self.screens = [composer]

        device = BackToComposer([settings])
        flows = Flows(device, lambda **e: None)
        run(flows._wait_for_caption_field())
        self.assertEqual([a for a in device.actions if a[0] == "key"], [("key", flows_module.KEY_BACK)])
        self.assertNotIn(("tap", (100.0, 90.0)), device.actions)  # SHARE

    def test_post_settings_that_will_not_go_back_fails_without_sharing(self):
        device = FakeDevice([lines(("Post settings", 90), ("SHARE", 90))])
        flows = Flows(device, lambda **e: None)
        with self.assertRaisesRegex(StepFailed, "composer with media"):
            run(flows._wait_for_caption_field())
        self.assertFalse(any(a[0] == "tap" for a in device.actions))
        self.assertEqual(sum(a == ("key", flows_module.KEY_BACK) for a in device.actions), 1)

    def test_picker_with_next_is_still_tapped(self):
        device = FakeDevice([lines(("Gallery", 200), ("Next", 60)), lines(("Gallery", 200), ("Next", 60)),
                             lines(("What's on your mind?", 300))])
        flows = Flows(device, lambda **e: None)

        async def gallery():
            return (100.0, 200.0)
        with patch.object(flows, "open_gallery", gallery):
            run(flows._compose_from_gallery())
        self.assertIn(("tap", (100.0, 60.0)), device.actions)

    def test_page_photo_picked_needs_no_next(self):
        device = FakeDevice([lines(("Say something about this photo...", 300)), lines(("Say something about this photo...", 300))])
        flows = Flows(device, lambda **e: None)

        async def gallery():
            return (100.0, 200.0)
        with patch.object(flows, "open_gallery", gallery):
            run(flows._compose_from_gallery())
        self.assertEqual(len([a for a in device.actions if a[0] == "tap"]), 1)

    def test_record_is_written_before_the_publish_tap(self):
        device = FakeDevice([lines(("Next", 50)), lines(("Post settings", 60)), lines(("Post settings", 60), ("SHARE", 60))])
        order = []
        original = device.tap

        async def tap(point):
            order.append(("tap", point))
            await original(point)
        device.tap = tap
        run(Flows(device, lambda **e: None).publish(lambda: order.append("recorded")))
        self.assertEqual(order[-2:], ["recorded", ("tap", (100.0, 60.0))])


class FindPostTests(unittest.TestCase):
    def test_skips_pinned_post_and_finds_ours_by_its_time_label(self):
        device = FakeDevice([lines(("Pinned post", 300), ("2m", 340), ("Natalie Smith", 420), ("Just now", 450))])
        device.icons["comment"] = (60.0, 600.0)
        device.screens.insert(1, lines(("Write a comment...", 1100)))
        flows = Flows(device, lambda **e: None)
        self.assertTrue(run(flows.scan_profile(PostItem("photo", "Morning coffee test"), 3, 1)))
        self.assertIn(("tap", (60.0, 600.0)), device.actions)

    def test_confirming_a_reel_sees_its_post_without_tapping_it(self):
        device = FakeDevice([lines(("All", 90), ("Village Stories", 400), ("Just now", 450))])
        device.icons["comment"] = (60.0, 600.0)
        flows = Flows(device, lambda **e: None)
        self.assertTrue(run(flows.scan_profile(PostItem("reel", "Clip"), 10, 1, open_comment=False)))
        self.assertFalse(any(a[0] == "tap" for a in device.actions))
        self.assertIn(("snapshot", "publish_post_found"), device.actions)

    def test_the_comment_button_is_found_drawn_larger_than_the_template(self):
        # Charlene Pamela's phone, December 2026: the button drawn 30 % larger than the template at that width.
        import cv2
        template = cv2.imread(str(screen.TEMPLATE_DIR / "comment.png"))
        image = np.full((1280, 608, 3), 255, np.uint8)
        size = round(template.shape[0] * 608 / 1080 * 1.3)
        image[1040:1040 + size, 80:80 + size] = cv2.resize(template, (size, size), interpolation=cv2.INTER_AREA)
        found = screen.find_template(image, template, 600, screen.ICON_SPREAD["comment"])
        self.assertIsNotNone(found)
        self.assertLess(abs(found[1] - (1040 + size / 2)), 4)
        self.assertIsNone(screen.find_template(image, template, 600))  # the old ±6 % missed it

    @staticmethod
    def icons_in_turn(*answers):
        answers = list(answers)
        return lambda: answers.pop(0) if len(answers) > 1 else answers[0]

    def test_a_tall_reel_whose_label_went_under_the_tab_bar_is_commented_on(self):
        # Perra Chell, Pixel 6, December 2026: "1m" seen with the comment row below the screen; after the
        # swipe the row shows but the label is under the tab bar and the 19-hour-old post below.
        seen = lines(("Posts", 110), ("Featured", 315), ("Perra Chell", 400), ("1m", 430))
        row_up = lines(("Posts", 110), ("See insights", 1070), ("Perra Chell", 1150), ("19h", 1180))
        device = FakeDevice([seen, row_up, lines(("Write a comment...", 1100))])
        device.icons["comment"] = self.icons_in_turn(None, (93.0, 1100.0))
        events = []
        flows = Flows(device, lambda **e: events.append(e))
        self.assertTrue(run(flows.scan_profile(PostItem("reel", "Here's something"), 10, 1)))
        self.assertIn(("tap", (93.0, 1100.0)), device.actions)
        found = next(e for e in events if e["event"] == "found")
        self.assertEqual(found.get("label"), "under the tab bar")

    def test_the_older_posts_own_button_is_not_taken_for_ours(self):
        seen = lines(("Perra Chell", 400), ("1m", 430))
        older_only = lines(("Maross Jestic", 470), ("19h", 500))
        device = FakeDevice([seen, older_only])
        device.icons["comment"] = self.icons_in_turn(None, (93.0, 900.0))  # below "19h": that post's button
        events = []
        flows = Flows(device, lambda **e: events.append(e))
        self.assertFalse(run(flows.scan_profile(PostItem("reel", "x"), 10, 1)))
        self.assertFalse(any(a[0] == "tap" for a in device.actions))
        self.assertEqual(events[-1]["event"], "stop")

    def test_a_recent_post_below_ours_bounds_the_comment_button_search(self):
        # Two posts within the allowed age on one screen: the button under the lower one is not ours.
        device = FakeDevice([lines(("Cedyn Martn", 400), ("13h", 430), ("Cedyn Martn", 770), ("20h", 800))])
        device.icons["comment"] = (93.0, 900.0)
        flows = Flows(device, lambda **e: None)
        with patch.object(device, "find_icon", wraps=device.find_icon) as find:
            run(flows.scan_profile(PostItem("reel", "x"), 10 ** 6, 1))
        self.assertEqual(find.call_args_list[0].kwargs, {"below": 430, "above": 800})

    def test_a_retried_comment_skips_the_older_post_under_a_hidden_label(self):
        # Cedyn Martn, December 2026: the Retry hours after the publish. Our 13-hour-old reel's label goes under
        # the tab bar; the day-old post below is older than the publish tap, so the button above it is ours.
        seen = lines(("All", 98), ("Cedyn Martn", 400), ("13h", 430))
        row_up = lines(("All", 98), ("See insights", 1000), ("Comment", 1092), ("Cedyn Martn", 1158), ("1d", 1180))
        device = FakeDevice([seen, row_up, lines(("Write a comment...", 1100))])
        device.icons["comment"] = self.icons_in_turn(None, (93.0, 1092.0))
        events = []
        flows = Flows(device, lambda **e: events.append(e))
        self.assertTrue(run(flows.scan_profile(PostItem("reel", "x"), 13 * 60 + 25, 1)))
        self.assertIn(("tap", (93.0, 1092.0)), device.actions)

    def test_a_confirm_look_counts_a_reel_whose_label_went_under_the_tab_bar(self):
        device = FakeDevice([lines(("Perra Chell", 400), ("Just now", 430)), lines(("19h", 1180))])
        device.icons["comment"] = self.icons_in_turn(None, (93.0, 1100.0))
        flows = Flows(device, lambda **e: None)
        self.assertTrue(run(flows.scan_profile(PostItem("reel", "Clip"), 10, 1, open_comment=False)))
        self.assertFalse(any(a[0] == "tap" for a in device.actions))

    def test_an_icon_search_stops_above_the_given_row(self):
        import cv2
        template = cv2.imread(str(screen.TEMPLATE_DIR / "comment.png"))
        image = np.full((1280, 576, 3), 255, np.uint8)
        size = round(template.shape[0] * 576 / 1080)
        image[1000:1000 + size, 80:80 + size] = cv2.resize(template, (size, size), interpolation=cv2.INTER_AREA)
        self.assertIsNotNone(screen.find_template(image, template, None, 0.06))
        self.assertIsNone(screen.find_template(image, template, None, 0.06, above=900))

    def test_a_fresh_label_without_its_comment_button_is_not_a_confirmed_reel(self):
        device = FakeDevice([lines(("All", 90), ("Village Stories", 400), ("Just now", 450))])
        flows = Flows(device, lambda **e: None)
        self.assertFalse(run(flows.scan_profile(PostItem("reel", "Clip"), 10, 1, open_comment=False)))

    def test_an_upload_error_facebook_stopped_ends_the_confirm_looks(self):
        # Its details offer no Try again (the screen stays the same): uncertain at once.
        device = FakeDevice([lines(("facebook", 100), ("Upload error. See details", 300))])
        flows = Flows(device, lambda **e: None)

        async def noop(*args, **kwargs):
            return None
        with patch.object(flows, "open_feed", noop), patch.object(flows, "open_profile", noop):
            with self.assertRaisesRegex(PublishUncertain, "Upload error"):
                run(flows.confirm_on_profile(PostItem("reel", "Clip"), 0.0))

    def test_the_confirm_looks_go_on_while_facebook_retries_the_upload(self):
        device = FakeDevice([lines(("facebook", 100), ("Upload error. Retrying...", 300))])
        flows = Flows(device, lambda **e: None)
        scans = []

        async def noop(*args, **kwargs):
            return None

        async def on_profile():
            return True

        async def scan(item, allowed, attempt, open_comment=True):
            scans.append(attempt)
            return attempt == 3  # the retry worked: the reel shows on the third look
        with patch.object(flows, "open_feed", noop), patch.object(flows, "open_profile", noop), \
                patch.object(flows, "refresh_profile", noop), patch.object(flows, "profile_to_top", noop), \
                patch.object(flows, "on_profile", on_profile), patch.object(flows, "scan_profile", scan):
            self.assertEqual(run(flows.confirm_on_profile(PostItem("reel", "Clip"), 0.0)), 3)
        self.assertEqual(scans, [1, 2, 3])
        self.assertIn(("snapshot", "upload_error"), device.actions)

    def test_an_upload_error_in_the_confirm_looks_is_retried_and_the_looks_start_over(self):
        feed = lines(("facebook", 100), ("What's on your mind?", 200))
        device = FakeDevice([lines(("facebook", 100), ("Upload error. See details", 300)),
                             lines(("Your reel couldn't be uploaded", 300), ("Try again", 800)),
                             feed])
        flows = Flows(device, lambda **e: None)
        scans = []

        async def noop(*args, **kwargs):
            return None

        async def on_profile():
            return True

        async def scan(item, allowed, attempt, open_comment=True):
            scans.append((attempt, device.now()))
            return len(scans) == 2
        with patch.object(flows, "open_feed", noop), patch.object(flows, "open_profile", noop), \
                patch.object(flows, "refresh_profile", noop), patch.object(flows, "profile_to_top", noop), \
                patch.object(flows, "on_profile", on_profile), patch.object(flows, "scan_profile", scan):
            self.assertEqual(run(flows.confirm_on_profile(PostItem("reel", "Clip"), 0.0)), 2)
        self.assertEqual(flows.upload_retries, 1)
        # The looks went on from the Try again tap, after the new upload's watch.
        self.assertEqual(scans[0][0], 1)
        self.assertGreater(scans[0][1], flows.upload_from + flows_module.REEL_COMMENT_WAITS[0] - 1)

    def test_a_retrying_upload_never_seen_on_the_profile_stays_uncertain(self):
        device = FakeDevice([lines(("facebook", 100), ("Upload error. Retrying...", 300))])
        flows = Flows(device, lambda **e: None)

        async def noop(*args, **kwargs):
            return None

        async def on_profile():
            return True

        async def scan(*args, **kwargs):
            return False
        with patch.object(flows, "open_feed", noop), patch.object(flows, "open_profile", noop), \
                patch.object(flows, "refresh_profile", noop), patch.object(flows, "profile_to_top", noop), \
                patch.object(flows, "on_profile", on_profile), patch.object(flows, "scan_profile", scan):
            with self.assertRaisesRegex(PublishUncertain, "Retrying.*did not show on the profile"):
                run(flows.confirm_on_profile(PostItem("reel", "Clip"), 0.0))

    def test_caption_is_not_needed_to_find_the_post(self):
        # Job 2's profile: the caption preview cut off under the tab bar, nothing of it readable.
        shown = lines(("All", 90), ("Natalie Smith", 150), ("5m", 180), ("Sticker Mule CEO", 250),
                      ("Jaime Chung", 1009), ("29m", 1039))
        device = FakeDevice([shown, lines(("Write a comment...", 1100))])
        device.icons["comment"] = (104.0, 944.0)
        flows = Flows(device, lambda **e: None)
        self.assertTrue(run(flows.scan_profile(PostItem("reel", "Newly elected congressional candidate"), 6, 2)))
        self.assertIn(("tap", (104.0, 944.0)), device.actions)

    def test_an_older_unpinned_post_ends_the_look(self):
        device = FakeDevice([lines(("Pinned post", 300), ("3d", 340), ("Old caption", 700), ("2h", 760))])
        events = []
        flows = Flows(device, lambda **e: events.append(e))
        self.assertFalse(run(flows.scan_profile(PostItem("photo", "Morning coffee test"), 3, 1)))
        self.assertEqual(events[-1]["reason"], "reached a post 120 min old")

    def test_profile_opened_past_our_post_is_scrolled_back_up_to_find_it(self):
        past = lines(("All", 150), ("Natalie Smith", 1660), ("14m", 1730))  # only our media in view
        ours = lines(("Natalie Smith", 400), ("Just now", 450), ("Jaime Chung", 1900), ("14m", 1970))
        device = FakeDevice([past, ours, lines(("Write a comment...", 1100))])
        device.icons["comment"] = (60.0, 600.0)
        events = []
        flows = Flows(device, lambda **e: events.append(e))
        self.assertTrue(run(flows.scan_profile(PostItem("reel", "Morning coffee test"), 6, 1)))
        swipes = [a for a in device.actions if a[0] == "swipe"]
        self.assertEqual(len(swipes), 1)
        self.assertLess(swipes[0][1][1], swipes[0][2][1])  # finger moves down: the list scrolls back up
        self.assertEqual([e["event"] for e in events if e.get("step") == "find post"], ["back_up", "back_up_moved"])

    def test_an_older_post_still_ends_the_look_after_two_back_ups(self):
        device = FakeDevice([lines(("Old caption", 700), ("2h", 760))])
        events = []
        flows = Flows(device, lambda **e: events.append(e))
        self.assertFalse(run(flows.scan_profile(PostItem("photo", "Morning coffee test"), 3, 1)))
        self.assertEqual([e["event"] for e in events if e.get("step") == "find post"],
                         ["back_up", "back_up_moved", "back_up", "back_up_moved", "stop"])
        self.assertEqual(len([a for a in device.actions if a[0] == "swipe"]), 2)

    def test_back_up_drags_from_the_older_posts_label_not_the_video(self):
        # Support report 2026-11-17: our reel's header under the tab bar, its video above "56m".
        covered = lines(("All", 50), ("Imperial USA Hub", 410), ("56m", 420), ("Anti-Trump MSN Host", 440))
        ours = lines(("Imperial USA Hub", 150), ("Just now", 170), ("Imperial USA Hub", 730), ("56m", 740))
        device = FakeDevice([covered, ours, lines(("Write a comment...", 1100))])
        device.icons["comment"] = (60.0, 600.0)
        events = []
        flows = Flows(device, lambda **e: events.append(e))
        self.assertTrue(run(flows.scan_profile(PostItem("reel", "Quick tip for today"), 10, 1)))
        swipe = next(a for a in device.actions if a[0] == "swipe")
        self.assertEqual(swipe[1][1], 420.0)  # starts on the "56m" label
        self.assertGreater(swipe[2][1], swipe[1][1])
        moved = next(e for e in events if e["event"] == "back_up_moved")
        self.assertEqual((moved["moved"], moved["scrolled"]), (600, True))
        self.assertIn(("snapshot", "comment_look_1_before_back_up"), device.actions)

    def test_a_back_up_that_does_not_move_the_list_is_logged(self):
        device = FakeDevice([lines(("Old caption", 400), ("56m", 420))])
        events = []
        flows = Flows(device, lambda **e: events.append(e))
        self.assertFalse(run(flows.scan_profile(PostItem("reel", "x"), 10, 1)))
        moved = [(e["moved"], e["scrolled"]) for e in events if e["event"] == "back_up_moved"]
        self.assertEqual(moved, [(0, False), (0, False)])

    def test_a_label_low_on_the_screen_still_drags_the_list_down(self):
        device = FakeDevice([lines(("Old caption", 1000), ("56m", 1020))])
        run(Flows(device, lambda **e: None).scan_profile(PostItem("reel", "x"), 10, 1))
        for _, start, end in [a for a in device.actions if a[0] == "swipe"]:
            self.assertGreater(end[1], start[1])

    def test_scanning_down_is_a_slow_drag(self):
        device = FakeDevice([lines(("Some page intro", 400))])
        durations = []
        original = device.swipe

        async def swipe(start, end, duration=0.35):
            durations.append(duration)
            await original(start, end, duration)
        device.swipe = swipe
        run(Flows(device, lambda **e: None).scan_profile(PostItem("reel", "x"), 10, 1))
        self.assertTrue(durations)
        self.assertTrue(all(d >= 1.0 for d in durations))

    def test_each_look_starts_from_the_top_of_the_profile(self):
        device = FakeDevice([lines(("All", 50), ("Some post", 400)), lines(("1.2K followers", 300))])
        self.assertTrue(run(Flows(device, lambda **e: None).profile_to_top()))
        swipe = next(a for a in device.actions if a[0] == "swipe")
        self.assertGreater(swipe[2][1], swipe[1][1])  # finger moves down: the list scrolls up
        order = []
        flows = Flows(FakeDevice(), lambda **e: None)

        def step(name, result=None):
            async def record(*args, **kwargs):
                order.append(name)
                return result
            return record
        with patch.object(flows, "open_feed", step("feed")), patch.object(flows, "open_profile", step("profile")), \
                patch.object(flows, "profile_to_top", step("top")), patch.object(flows, "scan_profile", step("scan", True)), \
                patch.object(flows, "write_comment", step("write")):
            run(flows.find_and_comment(PostItem("reel", "Clip", "hi"), published_at=0.0))
        self.assertEqual(order, ["feed", "profile", "top", "scan", "write"])

    def _profile_steps(self, flows, order, opened, on_profile, found_on=None):
        def step(name, result=None):
            async def record(*args, **kwargs):
                order.append(name)
                return result
            return record

        async def open_profile():
            order.append("profile")
            if not opened.pop(0):
                raise StepFailed("profile: the profile tap opened Create reel instead, 3 times")

        async def where():
            return on_profile.pop(0)

        async def scan(item, allowed, attempt, open_comment=True):
            order.append("scan")
            return attempt == found_on
        return [patch.object(flows, "open_feed", step("feed")), patch.object(flows, "open_profile", open_profile),
                patch.object(flows, "refresh_profile", step("refresh")), patch.object(flows, "on_profile", where),
                patch.object(flows, "profile_to_top", step("top")), patch.object(flows, "scan_profile", scan),
                patch.object(flows, "write_comment", step("write"))]

    def _with(self, patches, coroutine):
        for p in patches:
            p.start()
        try:
            return run(coroutine)
        finally:
            for p in patches:
                p.stop()

    def test_a_profile_that_does_not_open_on_the_first_look_is_opened_on_the_next(self):
        # Support report 2026-11-17 (profile_025): the first look's profile tap opened Create story and the
        # comment was skipped at once. The next look opens the profile again instead.
        flows = Flows(FakeDevice(), lambda **e: None)
        order = []
        patches = self._profile_steps(flows, order, opened=[False, True], on_profile=[False], found_on=2)
        self.assertEqual(self._with(patches, flows.find_and_comment(PostItem("reel", "Clip", "hi"), 0.0)), 2)
        self.assertEqual(order, ["feed", "profile", "feed", "profile", "top", "scan", "write"])

    def test_a_look_that_ended_off_the_profile_reopens_it_instead_of_scanning_the_feed(self):
        # Support report 2026-11-17 (profile_039): later looks refreshed and scanned the home feed.
        flows = Flows(FakeDevice(), lambda **e: None)
        order = []
        patches = self._profile_steps(flows, order, opened=[True, True], on_profile=[False], found_on=2)
        self.assertEqual(self._with(patches, flows.find_and_comment(PostItem("reel", "Clip", "hi"), 0.0)), 2)
        self.assertEqual(order, ["feed", "profile", "top", "scan", "feed", "profile", "top", "scan", "write"])

    def test_a_profile_that_never_opens_says_so_when_the_comment_is_skipped(self):
        flows = Flows(FakeDevice(), lambda **e: None)
        patches = self._profile_steps(flows, [], opened=[False] * 4, on_profile=[False] * 4)
        with self.assertRaises(StepFailed) as failed:
            self._with(patches, flows.find_and_comment(PostItem("reel", "Clip", "hi"), 0.0))
        self.assertIn("the profile did not open on the last look", str(failed.exception))

    def test_on_profile_tells_the_profile_from_the_feed_and_a_create_screen(self):
        def where(*shown):
            return run(Flows(FakeDevice([lines(*shown)]), lambda **e: None).on_profile())
        self.assertTrue(where(("All", 90), ("Photos", 90), ("Sharing Blocks", 300)))
        self.assertTrue(where(("Posts", 90), ("Natalie Smith", 400)))
        self.assertFalse(where(("facebook", 50), ("What's on your mind?", 300), ("1.2K followers", 900)))
        self.assertFalse(where(("Create reel", 90), ("Gallery", 260)))

    def test_a_post_up_to_10_minutes_old_is_new_on_every_look(self):
        device = FakeDevice()
        flows = Flows(device, lambda **e: None)
        limits = []

        async def nothing(item, allowed, attempt, open_comment=True):
            limits.append(allowed)
            return False

        async def noop():
            return None
        with patch.object(flows, "scan_profile", nothing), patch.object(flows, "open_feed", noop), \
                patch.object(flows, "open_profile", noop), patch.object(flows, "refresh_profile", noop), \
                patch.object(flows, "profile_to_top", noop):
            with self.assertRaises(StepFailed):
                run(flows.find_and_comment(PostItem("reel", "Clip", "hi"), published_at=-600.0))
        self.assertEqual(limits, [10, 10, 10, 10])

    def test_10m_counts_as_new_and_11m_ends_the_look(self):
        device = FakeDevice([lines(("10m", 450)), lines(("Write a comment...", 1100))])
        device.icons["comment"] = (60.0, 600.0)
        self.assertTrue(run(Flows(device, lambda **e: None).scan_profile(PostItem("reel", "x"), 10, 1)))
        device = FakeDevice([lines(("11m", 450))])
        self.assertFalse(run(Flows(device, lambda **e: None).scan_profile(PostItem("reel", "x"), 10, 1)))

    def _looks(self, kind, **kwargs):
        device = FakeDevice()
        flows = Flows(device, lambda **e: None)
        looks = []

        async def nothing(item, allowed, attempt, open_comment=True):
            looks.append((attempt, device.t))
            return False

        async def noop():
            return None
        with patch.object(flows, "scan_profile", nothing), patch.object(flows, "open_feed", noop), \
                patch.object(flows, "open_profile", noop), patch.object(flows, "refresh_profile", noop), \
                patch.object(flows, "profile_to_top", noop):
            with self.assertRaises(StepFailed):
                run(flows.find_and_comment(PostItem(kind, "Clip", "hi"), **kwargs))
        return [round(t) for _, t in looks]

    def test_a_photo_gets_three_looks_then_skip(self):
        self.assertEqual(self._looks("photo", published_at=0.0), [30, 55, 80])

    def test_a_reel_is_looked_for_at_30_s_then_1_2_and_2_min_later(self):
        self.assertEqual(self._looks("reel", published_at=0.0), [30, 90, 210, 330])

    def test_a_late_comment_job_looks_now_then_keeps_the_later_looks(self):
        self.assertEqual(flows_module.comment_looks("reel", 20), (30, 60, 120, 120))
        self.assertEqual(flows_module.comment_looks("reel", 100), (100, 110, 120))
        self.assertEqual(flows_module.comment_looks("photo", 500), (500,))

    def test_each_missed_look_and_the_found_post_leave_a_screenshot(self):
        device = FakeDevice([lines(("Old caption", 700), ("3h", 760))])
        flows = Flows(device, lambda **e: None)
        self.assertFalse(run(flows.scan_profile(PostItem("reel", "Morning coffee test"), 3, 2)))
        self.assertIn(("snapshot", "comment_look_2_post_not_there"), device.actions)
        device = FakeDevice([lines(("Just now", 450)), lines(("Write a comment...", 1100))])
        device.icons["comment"] = (60.0, 600.0)
        flows = Flows(device, lambda **e: None)
        self.assertTrue(run(flows.scan_profile(PostItem("reel", "Morning coffee test"), 3, 1)))
        self.assertIn(("snapshot", "comment_post_found"), device.actions)


class KeyboardTests(unittest.TestCase):
    def test_scroll_hides_the_keyboard_and_closes_the_sheet_first(self):
        device = FakeDevice()
        device.keyboard = [True, False]
        run(Flows(device, lambda **e: None).scroll((10, 900), (10, 300)))
        kinds = [action[0] if action[0] != "key" else ("key", action[1]) for action in device.actions]
        self.assertEqual(kinds, [("key", 111), ("key", 4), "swipe"])

    def test_scroll_refuses_while_the_keyboard_stays_up(self):
        device = FakeDevice()
        device.keyboard = [True, True]
        with self.assertRaises(StepFailed):
            run(Flows(device, lambda **e: None).scroll((10, 900), (10, 300)))
        self.assertNotIn("swipe", [action[0] for action in device.actions])

    def test_comment_is_not_sent_when_the_box_shows_other_text(self):
        device = FakeDevice([lines(("Comment as Eliza", 1200)), lines(("By see see see", 1200))])
        device.icons["send"] = (500.0, 1200.0)
        with self.assertRaises(StepFailed):
            run(Flows(device, lambda **e: None).write_comment(PostItem("reel", "Clip", "share our thought")))
        self.assertNotIn(("tap", (500.0, 1200.0)), device.actions)

    def test_empty_comment_sheet_is_recognised(self):
        device = FakeDevice([lines(("Get the ball rolling", 400), ("Comment as Eliza", 1200)),
                             lines(("share our thought", 1200)), lines(("share our thought", 600))])
        device.icons["send"] = (500.0, 1200.0)
        run(Flows(device, lambda **e: None).write_comment(PostItem("reel", "Clip", "share our thought")))
        self.assertIn(("tap", (500.0, 1200.0)), device.actions)


class GetReadyTests(unittest.TestCase):
    def test_consent_is_allowed_and_the_composer_left_without_posting(self):
        device = FakeDevice([lines(("What's on your mind?", 300)), lines(("Gallery", 900)),
                             lines(("Allow access to your camera roll", 400), ("Allow", 1100)),
                             lines(("Gallery", 200))])
        events = []
        flows = Flows(device, lambda **e: events.append(e))

        async def ok():
            return None
        with patch.object(flows, "open_feed", ok), patch.object(flows, "discard_until_feed", ok), \
                patch.object(flows, "pin_to_home_screen", ok):
            run(flows.get_ready())
        kinds = [e["event"] for e in events]
        self.assertIn("gallery_ready", kinds)
        self.assertIn("camera roll consent", [e.get("kind") for e in events])
        self.assertIn(("key", 4), device.actions)
        self.assertNotIn("about_to_publish", kinds)

    def _ready(self, device, gallery=None):
        events = []
        flows = Flows(device, lambda **e: events.append(e))

        async def ok():
            return None
        patches = [patch.object(flows, "open_feed", ok), patch.object(flows, "discard_until_feed", ok),
                   patch.object(flows, "pin_to_home_screen", ok)]
        if gallery:
            patches.append(patch.object(flows, "open_gallery", gallery))
        for p in patches:
            p.start()
        try:
            run(flows.get_ready())
        finally:
            for p in patches:
                p.stop()
        return events

    def test_get_ready_goes_through_reel_and_allows_camera_roll_access(self):
        menu = lines(("Create story", 530), ("Post", 158), ("Story", 229), ("B Reel", 297), ("Live", 369))
        device = FakeDevice([menu, lines(("Allow Facebook to access your camera roll", 400), ("Allow", 1100)),
                             lines(("Recents", 300), ("Gallery", 200))])
        device.icons["create"] = (426.0, 90.0)

        async def composer():
            raise AssertionError("the composer route is only a fallback")
        events = self._ready(device, composer)
        taps = [a[1] for a in device.actions if a[0] == "tap"]
        self.assertEqual(taps, [(426.0, 90.0), (100.0, 297.0), (100.0, 1100.0)])
        self.assertIn({"event": "gallery_ready", "route": "reel"}, events)
        self.assertIn(("key", 4), device.actions)
        self.assertNotIn("about_to_publish", [e["event"] for e in events])

    def test_get_ready_uses_the_composer_when_the_plus_menu_has_no_reel(self):
        device = FakeDevice([lines(("Create story", 530), ("Post", 158), ("Story", 229), ("Live", 369))])
        device.icons["create"] = (426.0, 90.0)
        called = []

        async def composer():
            called.append(True)
            return (100.0, 200.0)
        events = self._ready(device, composer)
        self.assertEqual(called, [True])
        self.assertIn({"event": "gallery_ready", "route": "composer"}, events)

    def test_get_ready_falls_back_to_the_composer_when_the_reel_picker_does_not_open(self):
        menu = lines(("Create story", 530), ("Post", 158), ("Story", 229), ("B Reel", 297), ("Live", 369))
        device = FakeDevice([menu, lines(("Something else", 400))])
        device.icons["create"] = (426.0, 90.0)
        called = []

        async def composer():
            called.append(True)
            return (100.0, 200.0)
        events = self._ready(device, composer)
        self.assertEqual(called, [True])
        self.assertIn("route", [e["event"] for e in events])
        self.assertIn({"event": "gallery_ready", "route": "composer"}, events)

    def test_get_ready_reports_both_routes_when_both_fail(self):
        menu = lines(("Create story", 530), ("Post", 158), ("Story", 229), ("B Reel", 297), ("Live", 369))
        device = FakeDevice([menu, lines(("Something else", 400))])
        device.icons["create"] = (426.0, 90.0)

        async def composer():
            raise StepFailed("picker: none of ['Gallery'] appeared")
        with self.assertRaises(StepFailed) as failed:
            self._ready(device, composer)
        self.assertIn("reel picker", str(failed.exception))
        self.assertIn("then the post composer: picker", str(failed.exception))

    def test_composer_with_a_photo_video_row_opens_the_picker(self):
        device = FakeDevice([lines(("What's on your mind?", 300)), lines(("Photo/video", 700)), lines(("Gallery", 200))])
        run(Flows(device, lambda **e: None).open_gallery())
        self.assertIn(("tap", (100.0, 700.0)), device.actions)

    def test_picker_with_selected_media_only_is_not_taken_for_the_consent(self):
        # "or allow access to all photos & videos." under the selected-media bar is an offer, not the consent.
        grid = lines(("New post", 90), ("Gallery", 200), ("Select multiple", 200),
                     ("You've allowed access to select media. You can add more", 300), ("Manage", 300),
                     ("or allow access to all photos & videos.", 340), ("View all", 541), ("media", 565))
        device = FakeDevice([lines(("What's on your mind?", 300)), lines(("Photo/video", 700)), grid])
        run(Flows(device, lambda **e: None).open_gallery())
        self.assertEqual([a for a in device.actions if a[0] == "tap"], [("tap", (100.0, 300.0)), ("tap", (100.0, 700.0))])

    def test_reel_picker_with_selected_media_only_is_open(self):
        grid = lines(("Create reel", 90), ("Gallery", 274), ("You've allowed access to select media.", 340),
                     ("or allow access to all photos & videos.", 380), ("View all", 541), ("media", 565))
        flows = Flows(FakeDevice([grid]), lambda **e: None)
        with patch.object(flows, "_reel_from_create_menu", AsyncMock(return_value=True)):
            self.assertTrue(run(flows.open_reel_picker()))

    def test_camera_roll_consent_is_still_seen(self):
        self.assertTrue(flows_module.asks_camera_roll(lines(("Allow access to your camera roll", 600), ("Allow access", 680))))
        self.assertTrue(flows_module.asks_camera_roll(lines(("Allow Facebook to access your photos?", 600))))
        self.assertFalse(flows_module.asks_camera_roll(lines(("or allow access to all photos & videos.", 340))))

    def test_composer_with_only_icons_opens_the_picker(self):
        device = FakeDevice([lines(("What's on your mind?", 300)),
                             lines(("New post", 90), ("What's on your mind?", 360), ("GIF", 1190), ("Next", 1190)),
                             lines(("New post", 90), ("Gallery", 200))])
        run(Flows(device, lambda **e: None).open_gallery())
        self.assertIn(("tap", (device.pt(90, 0)[0], 1190.0)), device.actions)

    def test_composer_with_a_centred_icon_bar_taps_the_photo_icon_left_of_gif(self):
        gif_x = FakeDevice().pt(540, 0)[0]
        device = FakeDevice([lines(("What's on your mind?", 300)),
                             [Line("New post", (100.0, 90.0)), Line("GIF", (gif_x, 1390.0))],
                             lines(("New post", 90), ("Gallery", 200))])
        run(Flows(device, lambda **e: None).open_gallery())
        self.assertIn(("tap", (gif_x - device.pt(255, 0)[0], 1390.0)), device.actions)

    def test_four_icon_bar_taps_the_photo_icon_one_slot_left_of_gif(self):
        # "New post" with Music/People/Location chips and a bar of photo, GIF, sticker, video: the photo icon
        # is one slot left of GIF, so the five-icon bar's two-slot offset would tap empty space.
        device = FakeDevice()
        gif = (device.pt(476, 0)[0], 1396.0)
        photo = (device.pt(349, 0)[0], 1396.0)
        device.screens = [lines(("What's on your mind?", 300)),
                          [Line("New post", (100.0, 90.0)), Line("Done", (990.0, 90.0)), Line("Music", (140.0, 530.0)),
                           Line("What's on your mind?", (280.0, 690.0)), Line("GIF", gif), Line("::", (60.0, 1550.0))],
                          lines(("New post", 90), ("Gallery", 200))]
        device.icons["composer_photo"] = photo
        run(Flows(device, lambda **e: None).open_gallery())
        self.assertIn(("tap", photo), device.actions)
        self.assertNotIn(("tap", (gif[0] - device.pt(255, 0)[0], gif[1])), device.actions)

    def test_photo_icon_off_the_gif_row_is_not_tapped(self):
        gif_x = FakeDevice().pt(540, 0)[0]
        device = FakeDevice([lines(("What's on your mind?", 300)),
                             [Line("New post", (100.0, 90.0)), Line("GIF", (gif_x, 1390.0))],
                             lines(("New post", 90), ("Gallery", 200))])
        device.icons["composer_photo"] = (100.0, 400.0)
        run(Flows(device, lambda **e: None).open_gallery())
        self.assertNotIn(("tap", (100.0, 400.0)), device.actions)
        self.assertIn(("tap", (gif_x - device.pt(255, 0)[0], 1390.0)), device.actions)

    def test_composer_icon_bar_without_a_readable_gif_is_found_by_the_photo_icon(self):
        device = FakeDevice([lines(("What's on your mind?", 300)),
                             lines(("New post", 90), ("What's on your mind?", 360)),
                             lines(("New post", 90), ("Gallery", 200))])
        device.icons["composer_photo"] = (285.0, 1196.0)
        run(Flows(device, lambda **e: None).open_gallery())
        self.assertIn(("tap", (285.0, 1196.0)), device.actions)

    def test_composer_photo_template_finds_the_icon_bar(self):
        import cv2
        image = np.full((1280, 576, 3), 255, np.uint8)
        icon = cv2.imread(str(screen.TEMPLATE_DIR / "composer_photo.png"))
        small = cv2.resize(icon, None, fx=576 / 1080, fy=576 / 1080, interpolation=cv2.INTER_AREA)
        image[1174:1174 + small.shape[0], 130:130 + small.shape[1]] = small
        found = screen.find_template(image, screen.load_templates()["composer_photo"])
        self.assertIsNotNone(found)
        self.assertLess(abs(found[0] - 152), 4)

    def test_prompt_tap_that_opens_nothing_is_tried_again_without_a_fail_screenshot(self):
        feed = lines(("facebook", 100), ("What's on your mind?", 300))
        device = FakeDevice([feed] + [lines(("What's on your mind?", 60), ("Stories", 130))] * 12
                            + [feed, feed, lines(("Photo/video", 700)), lines(("Gallery", 200))])
        run(Flows(device, lambda **e: None).open_gallery())
        self.assertIn(("tap", (100.0, 700.0)), device.actions)
        self.assertFalse([a for a in device.actions if a[0] == "snapshot" and a[1].startswith("fail_")])

    def test_old_post_prompt_on_opening_the_composer_is_discarded(self):
        device = FakeDevice([lines(("What's on your mind?", 300)),
                             lines(("Continue editing your last post?", 500), ("CONTINUE EDITING", 640), ("DISCARD", 800), ("GIF", 1190)),
                             lines(("New post", 90), ("GIF", 1190)), lines(("New post", 90), ("Gallery", 200))])
        run(Flows(device, lambda **e: None).open_gallery())
        taps = [a[1] for a in device.actions if a[0] == "tap"]
        self.assertEqual(taps[1], (100.0, 800.0))
        self.assertEqual(taps[2], (device.pt(90, 0)[0], 1190.0))

    def test_discard_prompt_is_left_alone_outside_a_starting_step(self):
        device = FakeDevice([lines(("Discard changes?", 500), ("DISCARD", 800), ("Next", 60))])
        run(Flows(device, lambda **e: None).wait_for("composer next", ["Next"], exact=True))
        self.assertEqual(device.actions, [])

    def test_runner_result_is_ready_or_failed(self):
        async def ready(self_):
            return None

        async def broken(self_):
            raise StepFailed("picker: still asking for camera roll access")
        with patch.object(Flows, "get_ready", ready):
            self.assertEqual(run(job.run_get_ready(FakeDevice(), lambda **e: None))["status"], "ready")
        with patch.object(Flows, "get_ready", broken):
            result = run(job.run_get_ready(FakeDevice(), lambda **e: None))
        self.assertEqual(result["status"], "failed")
        self.assertIn("camera roll", result["reason"])


class WarmingTests(unittest.TestCase):
    FEED = [Line("facebook", (60, 40)), Line("What's on your mind?", (300, 200))]
    OPTIONS = {"surface": "news_feed", "auto": False, "max_seconds": 60, "pace": "quick", "reread": False,
               "long_breaks": False}

    def device(self, screens=None):
        device = FakeDevice(screens or [self.FEED])
        device.height = 1280
        device.focus = lambda: "com.facebook.katana/.LoginActivity"
        device._warmed = False
        return device

    def test_only_long_plain_text_mid_screen_can_be_read(self):
        lines = [Line("A long caption about the morning market in town", (300, 600)),
                 Line("Like", (100, 620)),
                 Line("Up in the header with plenty of words to read it", (300, 100)),
                 Line("Read the whole story at example.com right now today", (300, 640)),
                 Line("A caption with a #hashtag that opens another page", (300, 660))]
        self.assertEqual([line.text for line in screen.readable_lines(lines, 1280)],
                         ["A long caption about the morning market in town"])
        self.assertEqual(screen.readable_lines(lines + [Line("Sponsored", (100, 500))], 1280), [])

    def test_a_session_scrolls_until_its_time_is_up_and_touches_nothing_else(self):
        device = self.device()
        outcome = run(Flows(device, lambda **e: None).visit(self.OPTIONS))
        self.assertGreater(outcome["scroll_actions"], 3)
        self.assertEqual(outcome["stop_reason"], "finished")
        self.assertEqual(outcome["warming_surface"], "news_feed")
        self.assertFalse([action for action in device.actions if action[0] in ("tap", "key", "paste")])

    def test_a_post_is_opened_only_by_its_text_and_closed_only_if_it_opened(self):
        caption = Line("A long caption about the morning market in town", (300, 600))
        opened = [Line("Write a comment", (300, 1200))]
        device = self.device([self.FEED + [caption]] * 6 + [opened] + [self.FEED + [caption]])
        with patch("phone.flows.random.randint", lambda low, high: low):
            run(Flows(device, lambda **e: None).browse(60))
        taps = [action[1] for action in device.actions if action[0] == "tap"]
        self.assertIn(caption.point, taps)
        self.assertEqual(set(taps), {caption.point})

    def warm_taps(self, screens):
        device = self.device(screens)
        with patch("phone.flows.random.random", lambda: 0.1), patch("phone.flows.random.randint", lambda low, high: 1):
            run(Flows(device, lambda **e: None).warm(scrolls=6))
        return device, [action[1] for action in device.actions if action[0] == "tap"]

    def test_the_warm_up_before_a_post_only_taps_post_text(self):
        caption = Line("A long caption about the morning market in town", (300, 600))
        _, taps = self.warm_taps([self.FEED + [caption]])
        self.assertTrue(taps)
        self.assertEqual(set(taps), {caption.point})

    def test_the_warm_up_before_a_post_just_scrolls_without_post_text(self):
        device, taps = self.warm_taps([self.FEED + [Line("Like", (100, 620))]])
        self.assertEqual(taps, [])
        self.assertTrue([action for action in device.actions if action[0] == "swipe"])

    def test_back_is_not_pressed_when_the_caption_only_expanded(self):
        caption = Line("A long caption about the morning market in town", (300, 600))
        device = self.device([self.FEED + [caption]])
        run(Flows(device, lambda **e: None)._read_post(caption, lambda seconds: asyncio.sleep(0)))
        self.assertNotIn(("key", phone_device.KEY_BACK), device.actions)

    def test_back_closes_the_full_screen_viewer_a_post_opened(self):
        caption = Line("A long caption about the morning market in town", (300, 600))
        device = self.device([self.FEED])
        windows = iter(["com.facebook.katana/.LoginActivity", "com.facebook.katana/.ImmersiveActivity"])
        device.focus = lambda: next(windows, "com.facebook.katana/.LoginActivity")
        run(Flows(device, lambda **e: None)._read_post(caption, lambda seconds: asyncio.sleep(0)))
        self.assertIn(("key", phone_device.KEY_BACK), device.actions)

    PROFILE_END = [Line("Last post caption from long ago", (300, 400)), Line("Like", (100, 600)),
                   Line("Comment", (300, 600)), Line("Share", (500, 600))]

    def own_page_visit(self, device):
        calls = []

        async def to_feed(self_):
            calls.append("feed")

        async def to_profile(self_):
            calls.append("profile")
        options = dict(self.OPTIONS, surface="profile")
        with patch.object(Flows, "discard_until_feed", to_feed), patch.object(Flows, "open_profile", to_profile), \
                patch("phone.flows.random.random", lambda: 0.5):
            outcome = run(Flows(device, lambda **e: None).visit(options))
        return outcome, calls

    def test_the_end_of_the_own_page_goes_back_to_the_feed(self):
        device = self.device([self.PROFILE_END])
        outcome, calls = self.own_page_visit(device)
        self.assertEqual(calls, ["feed", "profile", "feed"])  # back to the feed, not swiping at the last post
        self.assertEqual(outcome["stop_reason"], "finished")
        self.assertGreater(device.t, 55)  # the rest of the time was spent on the feed

    def test_a_profile_that_still_scrolls_is_browsed_to_the_end_of_its_time(self):
        device = self.device()
        swipes = lambda: sum(action[0] == "swipe" for action in device.actions)

        async def moving(self_=None):
            device.t += 0.3
            return [Line(f"Post {swipes()} line {i}", (300, 300 + i * 200)) for i in range(4)]
        device.read = moving
        _, calls = self.own_page_visit(device)
        self.assertEqual(calls, ["feed", "profile"])

    def test_a_blank_screen_is_not_the_end_of_a_page(self):
        self.assertFalse(screen.same_screen([], []))
        self.assertTrue(screen.same_screen(self.PROFILE_END, self.PROFILE_END))
        moved = [Line(line.text, (line.point[0], line.point[1] - 300)) for line in self.PROFILE_END]
        self.assertFalse(screen.same_screen(self.PROFILE_END, moved))

    def test_a_request_to_stop_ends_the_session_at_the_next_safe_point(self):
        device = self.device()
        asks = iter([False, False, True])
        outcome = run(Flows(device, lambda **e: None).visit(self.OPTIONS, lambda: next(asks, True)))
        self.assertLessEqual(outcome["scroll_actions"], 1)
        self.assertEqual(outcome["stop_reason"], "asked_to_stop")

    def test_a_logged_out_account_is_blocked_not_failed(self):
        device = self.device([[Line("Log in", (300, 600)), Line("Create new account", (300, 800))]])

        async def no_feed(self_):
            return None
        with patch.object(Flows, "open_feed", no_feed):
            result = run(job.run_warming(device, self.OPTIONS, lambda **e: None))
        self.assertEqual(result["status"], "blocked")
        self.assertTrue(result["account_blocked"])
        self.assertEqual(device.actions[-1], ("key", job.KEY_HOME))

    def test_leaving_facebook_reopens_it_once_then_fails(self):
        device = self.device()
        device.focus = lambda: "com.android.launcher/.Launcher"
        opens = []

        async def no_feed(self_):
            opens.append(1)
        with patch.object(Flows, "open_feed", no_feed):
            result = run(job.run_warming(device, self.OPTIONS, lambda **e: None))
        self.assertEqual(result["status"], "failed")
        self.assertIn("left Facebook", result["reason"])
        self.assertEqual(len(opens), 2)  # the job's open, then the one reopening

    def test_a_finished_session_reports_completed_and_goes_home(self):
        device = self.device()

        async def no_feed(self_):
            return None
        with patch.object(Flows, "open_feed", no_feed):
            result = run(job.run_warming(device, self.OPTIONS, lambda **e: None))
        self.assertEqual(result["status"], "completed")
        self.assertEqual(device.actions[-1], ("key", job.KEY_HOME))


class PageHeaderTests(unittest.TestCase):
    def test_the_name_is_the_line_right_above_the_follower_count(self):
        header = lines(("Finish setting up", 200), ("DailyScope USA", 520), ("1.2K followers · 16 following", 557),
                       ("Create reel", 700))
        self.assertEqual(screen.page_header(header, 576),
                         {"kind": "page", "name": "DailyScope USA", "followers": 1200})

    def test_a_name_split_by_ocr_is_joined_left_to_right(self):
        header = [Line("Express Desk", (300.0, 520.0)), Line("The", (120.0, 522.0)),
                  Line("3,456 followers", (150.0, 560.0))]
        self.assertEqual(screen.page_header(header, 576)["name"], "The Express Desk")

    def test_a_category_line_between_the_name_and_the_count_is_skipped(self):
        header = lines(("Metro News", 480), ("News & media website", 520), ("10 followers · 2 following", 557))
        self.assertEqual(screen.page_header(header, 576), {"kind": "page", "name": "Metro News", "followers": 10})
        header = lines(("Ridge Times", 480), ("Page · Newspaper", 520), ("57 followers", 557))
        self.assertEqual(screen.page_header(header, 576)["name"], "Ridge Times")

    def test_no_count_line_or_a_personal_profile_gives_nothing(self):
        self.assertIsNone(screen.page_header(lines(("DailyScope USA", 520), ("Followers", 560)), 576))
        self.assertIsNone(screen.page_header(lines(("Dara Sok", 520), ("500 friends", 557)), 576))

    def test_a_name_far_above_is_not_taken_but_the_count_still_is(self):
        header = lines(("Cover photo text", 100), ("0 followers · 0 following", 557))
        self.assertEqual(screen.page_header(header, 576), {"kind": "page", "followers": 0})

    def test_a_visit_on_its_own_page_reports_the_header(self):
        header = lines(("DailyScope USA", 520), ("66K followers · 16 following", 557), ("Posts", 900))
        device = WarmingTests.device(WarmingTests(), [header])
        options = {**WarmingTests.OPTIONS, "surface": "profile"}

        async def nothing(self_):
            return None
        with patch.object(Flows, "discard_until_feed", nothing), patch.object(Flows, "open_profile", nothing):
            outcome = run(Flows(device, lambda **e: None).visit(options))
        self.assertEqual(outcome["account_snapshot"], {"kind": "page", "name": "DailyScope USA", "followers": 66000})

    def test_an_unreadable_header_never_fails_the_visit(self):
        device = WarmingTests.device(WarmingTests(), [lines(("Posts", 900))])
        options = {**WarmingTests.OPTIONS, "surface": "profile"}

        async def nothing(self_):
            return None
        with patch.object(Flows, "discard_until_feed", nothing), patch.object(Flows, "open_profile", nothing):
            outcome = run(Flows(device, lambda **e: None).visit(options))
        self.assertNotIn("account_snapshot", outcome)
        self.assertFalse(outcome["warming_surface_fallback"])


class JobTests(unittest.TestCase):
    def setUp(self):
        # The ☰ menu check before composing: these accounts act as a Page unless a test says otherwise.
        acting = patch.object(job, "acting_as", lambda flows: asyncio.sleep(0, "page"))
        acting.start()
        self.addCleanup(acting.stop)

    def run_job(self, publish=None, wait=None, start=None, comment=None, comment_now=True, kind="photo", look=None):
        device = FakeDevice()
        events = []

        async def ok(*args, **kwargs):
            return None

        async def tapped(self_, before_tap):
            before_tap()
            return 10.0

        async def published(self_, item, at):
            return 12.0
        patches = [patch.object(Flows, "open_feed", ok), patch.object(Flows, "discard_until_feed", ok),
                   patch.object(Flows, "warm", ok),
                   patch.object(Flows, "start_post", start or ok), patch.object(Flows, "publish", publish or tapped),
                   patch.object(Flows, "wait_published", wait or published),
                   patch.object(Flows, "find_and_comment", comment or (lambda *a, **k: ok()))]
        if look:
            patches.append(patch.object(Flows, "_look_for_post", look))
        for item in patches:
            item.start()
        try:
            with patch.object(job, "media_mime", lambda path: "image/jpeg"):
                result = run(job.run_post(device, PostItem(kind, "Morning coffee test", "First!"),
                                          "/media/a.jpg", lambda **e: events.append(e), comment_now=comment_now))
        finally:
            for item in patches:
                item.stop()
        return result, device, events

    def test_a_reel_is_made_again_once_after_facebook_was_restarted_over_frozen_processing(self):
        calls, checks = [], []

        async def start(self_, item):
            calls.append(item)
            if len(calls) == 1:
                raise flows_module.ProcessingStuck("reel editor: Facebook was still processing the video")

        async def acting(flows):
            checks.append(1)
            return "page"

        with patch.object(job, "acting_as", acting):
            result, _, events = self.run_job(start=start)
        self.assertEqual(result["status"], "published")
        self.assertEqual((len(calls), len(checks), result["processing_restarts"]), (2, 2, 1))
        self.assertIn(("retry", "compose"), [(e["event"], e.get("step")) for e in events])

    def test_frozen_processing_twice_fails_before_publishing(self):
        calls, published = [], []

        async def start(self_, item):
            calls.append(item)
            raise flows_module.ProcessingStuck("reel editor: Facebook was still processing the video")

        async def publish(self_, before_tap):
            published.append(1)
            return 10.0

        result, _, _ = self.run_job(start=start, publish=publish, kind="reel")
        self.assertEqual((result["status"], result["stage"]), ("failed", "compose"))
        self.assertEqual((len(calls), published), (2, []))

    def test_published_with_comment(self):
        async def commented(self_, item, at, waits, max_age):
            return 2
        result, device, _ = self.run_job(comment=commented)
        self.assertEqual((result["status"], result["comment"], result["comment_looks"]), ("published", "posted", 2))
        self.assertEqual(device.deleted, ["content://agent/media/1"])

    def test_confirmed_post_lingers_and_scrolls_before_home_with_comment_deferred(self):
        with patch.object(job.random, "uniform", return_value=4.0):
            result, device, events = self.run_job(comment_now=False)
        self.assertEqual((result["status"], result["comment"]), ("published", "pending"))
        self.assertEqual(result["seconds"], 9)  # two four-second pauses plus the swipe
        self.assertEqual([a[0] for a in device.actions], ["swipe", "key"])
        self.assertEqual(device.actions[-1], ("key", phone_device.KEY_HOME))
        self.assertIn("after_success", [e["event"] for e in events])

    def test_confirmed_follow_up_comment_lingers_before_home(self):
        device = FakeDevice([lines(("facebook", 100), ("What's on your mind?", 200))])
        events = []

        async def commented(*args):
            return 1

        with patch.object(Flows, "find_and_comment", commented), patch.object(job.random, "uniform", return_value=4.0):
            result = run(job.run_comment(device, PostItem("reel", "Clip", "First!"), lambda **e: events.append(e)))
        self.assertEqual(result["comment"], "posted")
        self.assertGreaterEqual(device.now(), 9)
        self.assertEqual([a[0] for a in device.actions], ["swipe", "key"])
        self.assertEqual(device.actions[-1], ("key", phone_device.KEY_HOME))

    def test_a_retried_comment_looks_for_a_post_no_older_than_the_publish_tap(self):
        device = FakeDevice([lines(("facebook", 100), ("What's on your mind?", 200))])
        seen = {}

        async def commented(flows, item, published_at, waits=None, max_age_minutes=None):
            seen.update(waits=waits, max_age=max_age_minutes)
            return 1

        with patch.object(Flows, "find_and_comment", commented), patch.object(job.random, "uniform", return_value=4.0):
            result = run(job.run_comment(device, PostItem("reel", "Clip", "First!"), lambda **e: None,
                                         posted_ago=13 * 3600))
        self.assertEqual(result["comment"], "posted")
        self.assertEqual(seen, {"waits": (0, 25, 25), "max_age": 13 * 60 + job.RETRY_AGE_SLACK_MINUTES})

    def test_optional_browsing_failure_keeps_publication_confirmed(self):
        async def dropped(*args):
            raise ConnectionResetError("stream closed")

        with patch.object(Flows, "scroll", dropped):
            result, device, events = self.run_job(comment_now=False)
        self.assertEqual(result["status"], "published")
        self.assertEqual(device.deleted, ["content://agent/media/1"])
        self.assertEqual(device.actions[-1], ("key", phone_device.KEY_HOME))
        self.assertIn("after_success_skipped", [e["event"] for e in events])

    def test_uncertain_comment_does_not_browse(self):
        async def uncertain(*args):
            raise job.CommentUncertain("send not confirmed")

        result, device, events = self.run_job(comment=uncertain)
        self.assertEqual((result["status"], result["comment"]), ("published", "uncertain"))
        self.assertNotIn("after_success", [e["event"] for e in events])
        self.assertFalse(any(a[0] == "swipe" for a in device.actions))

    def test_failure_before_the_tap_is_a_plain_failure(self):
        async def broken(self_, item):
            raise StepFailed("composer: none of ['Gallery'] appeared")
        result, device, _ = self.run_job(start=broken)
        self.assertEqual((result["status"], result["stage"]), ("failed", "compose"))
        self.assertEqual(device.deleted, ["content://agent/media/1"])

    def test_lost_stream_after_the_tap_is_uncertain_and_keeps_the_media(self):
        async def dropped(self_, item, at):
            raise ConnectionResetError("stream closed")
        result, device, events = self.run_job(wait=dropped)
        self.assertEqual((result["status"], result["stage"]), ("uncertain", "confirm"))
        self.assertEqual(device.deleted, [])
        self.assertEqual(result["media_left"], "content://agent/media/1")
        self.assertNotIn("after_success", [e["event"] for e in events])

    def test_approval_screen_stops_the_job_without_breaking_cleanup(self):
        async def stayed(self_, item):
            raise phone_device.ApprovalScreenUp("stayed open")

        async def stuck(self_):
            raise phone_device.ApprovalScreenUp("stayed open")
        with patch.object(job.Flows, "discard_until_feed", stuck):
            with patch.object(Flows, "open_feed", lambda self_: asyncio.sleep(0)), \
                    patch.object(Flows, "warm", lambda self_, **kw: asyncio.sleep(0)), \
                    patch.object(Flows, "start_post", stayed), \
                    patch.object(job, "media_mime", lambda path: "image/jpeg"):
                result = run(job.run_post(FakeDevice(), PostItem("photo", "Morning coffee test"), "/media/a.jpg",
                                          lambda **e: None))
        self.assertEqual((result["status"], result["stage"]), ("failed", "compose"))
        self.assertIn("stayed open", result["reason"])

    def test_a_post_on_the_personal_profile_is_skipped_before_anything_is_composed(self):
        """Faraknimela Corputty, December 2026: posts go out only as a Page."""
        composed = []

        async def start(self_, item):
            composed.append(item)
        with patch.object(job, "acting_as", lambda flows: asyncio.sleep(0, "profile")):
            result, device, _ = self.run_job(start=start)
        self.assertEqual((result["status"], result["stage"]), ("skipped_personal_profile", "identity"))
        self.assertIn("personal profile", result["reason"])
        self.assertEqual(composed, [])
        self.assertEqual(device.deleted, ["content://agent/media/1"])

    def test_a_menu_that_could_not_tell_lets_the_post_go_on(self):
        with patch.object(job, "acting_as", lambda flows: asyncio.sleep(0, None)):
            result, _, _ = self.run_job()
        self.assertEqual(result["status"], "published")

    def test_an_identity_check_during_the_upload_is_marked_on_the_uncertain_post(self):
        async def checkpoint(self_, item, at):
            raise AccountBlocked("Facebook asks to confirm this account's identity", kind=flows_module.IDENTITY_VERIFICATION)
        result, _, _ = self.run_job(wait=checkpoint)
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(result["account_block"], flows_module.IDENTITY_VERIFICATION)

    def test_logged_out_before_the_tap_blocks_the_account(self):
        async def logged_out(self_, item):
            raise AccountBlocked("Facebook shows its login screen")
        result, _, _ = self.run_job(start=logged_out)
        self.assertEqual(result["status"], "blocked")
        self.assertTrue(result["account_blocked"])

    def test_a_reel_is_published_only_once_seen_on_the_profile(self):
        looked = []

        async def seen(self_, item, at, waits, max_age, purpose):
            looked.append((at, purpose))
            return 2
        result, _, events = self.run_job(kind="reel", comment_now=False, look=seen)
        self.assertEqual((result["status"], result["confirm_looks"]), ("published", 2))
        self.assertEqual(looked, [(10.0, "confirm")])  # the looks are timed from the publish tap

    def test_a_reel_whose_upload_bar_came_and_went_skips_the_profile(self):
        async def uploaded(self_, item, at):
            self_.upload_seen = True
            return 12.0

        async def never(*args):
            raise AssertionError("the upload bar already confirmed the reel")
        result, _, _ = self.run_job(kind="reel", comment_now=False, wait=uploaded, look=never)
        self.assertEqual(result["status"], "published")
        self.assertNotIn("confirm_looks", result)

    def test_a_reel_missing_from_the_profile_is_uncertain_not_published(self):
        # Seen on a phone: the upload bar went, then Facebook showed "Upload error. Retrying...".
        async def missing(self_, item, at, waits, max_age, purpose):
            raise StepFailed("reel not confirmed: the post did not show on the profile after 4 looks")
        result, device, events = self.run_job(kind="reel", comment_now=False, look=missing)
        self.assertEqual((result["status"], result["stage"]), ("uncertain", "confirm_profile"))
        self.assertIn("did not show on the profile", result["reason"])
        self.assertEqual(result["media_left"], "content://agent/media/1")
        self.assertNotIn("published", [e["event"] for e in events])

    def test_an_unconfirmed_reel_whose_upload_may_still_finish_is_marked_pending(self):
        async def stalled(self_, item, at):
            self_.upload_restarts = 1
            self_.upload_pending = True
            raise PublishUncertain("Facebook still showed its Posting bar 900 s after the publish tap")
        result, _, _ = self.run_job(kind="reel", comment_now=False, wait=stalled)
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual((result["upload_restarts"], result["upload_pending"]), (1, True))

    def test_a_reel_unconfirmed_for_another_reason_is_not_marked_pending(self):
        async def missing(self_, item, at, waits, max_age, purpose):
            raise StepFailed("reel not confirmed: the post did not show on the profile after 4 looks")
        result, _, _ = self.run_job(kind="reel", comment_now=False, look=missing)
        self.assertEqual(result["status"], "uncertain")
        self.assertNotIn("upload_pending", result)

    def test_a_photo_is_not_looked_for_before_it_counts(self):
        async def never(*args):
            raise AssertionError("a photo is confirmed on the feed")
        result, _, _ = self.run_job(comment_now=False, look=never)
        self.assertEqual(result["status"], "published")

    def test_skipped_comment_keeps_the_post_published(self):
        async def missing(self_, item, at, waits, max_age):
            raise StepFailed("comment skipped: the post did not show on the profile after 3 looks")
        result, _, events = self.run_job(comment=missing)
        self.assertEqual((result["status"], result["comment"]), ("published", "skipped"))
        self.assertIn("comment_skipped", [e["event"] for e in events])

    def test_an_account_stopped_during_the_comment_keeps_the_post_published(self):
        async def stopped(self_, item, at, waits, max_age):
            raise job.AccountBlocked("checkpoint")
        result, device, _ = self.run_job(comment=stopped)
        self.assertEqual((result["status"], result["comment"]), ("published", "blocked"))
        self.assertTrue(result["account_blocked"])
        self.assertEqual(device.deleted, ["content://agent/media/1"])  # not kept as for an uncertain post

    def test_a_dropped_stream_during_the_comment_keeps_the_post_published(self):
        async def dropped(self_, item, at, waits, max_age):
            raise ConnectionResetError("stream closed")
        result, _, events = self.run_job(comment=dropped)
        self.assertEqual((result["status"], result["comment"]), ("published", "uncertain"))
        self.assertIn("comment_uncertain", [e["event"] for e in events])

    def test_the_comment_looks_go_from_the_publish_tap(self):
        """A post already confirmed has had its first wait: the first look comes at once, in the same job."""
        seen = []

        async def commented(self_, item, at, waits, max_age):
            seen.append(at)
            return 1
        self.run_job(comment=commented)
        self.assertEqual(seen, [10.0])  # the tap time, not a fresh start after confirmation


if __name__ == "__main__":
    unittest.main()


def test_a_location_prompt_is_always_refused():
    from phone.screen import Line, interruption

    def on(*texts):
        return [Line(text, (300.0, 600.0 + 80 * i)) for i, text in enumerate(texts)]

    kind, action, point = interruption(on("Allow Facebook to access this device’s location?",
                                          "While using the app", "Only this time", "Don’t allow"))
    assert (kind, action, point) == ("location prompt", "tap", (300.0, 840.0))
    kind, action, point = interruption(on("Turn on Location Services", "Settings", "Cancel"))
    assert (kind, action, point) == ("location prompt", "tap", (300.0, 760.0))
    # No refusing button read: Back, never Allow.
    assert interruption(on("Allow location access", "Allow", "Continue")) == ("location prompt", "back", None)
    # A post that only mentions a location is no prompt.
    assert interruption(on("If you'll be voting in a new location", "Change state")) is None


class PostingScreenFixTests(unittest.TestCase):
    """Four posting failures of December 2026's batch: each a Facebook screen the flow did not know."""

    FEED = [("facebook", 100), ("What's on your mind?", 200)]

    def test_a_feed_prompt_split_by_a_floating_button_still_counts_as_the_feed(self):
        # profile_580: Facebook's round Home button over the box; OCR read "What's on your" and "d?".
        device = FakeDevice([lines(("facebook", 100), ("What's on your", 200), ("d?", 200), ("Stories", 300))])
        flows = Flows(device, lambda **e: None)
        run(flows.discard_until_feed())
        self.assertFalse([a for a in device.actions if a[0] in ("tap", "key", "swipe")])
        self.assertIsNotNone(flows_module.feed_prompt(flows.feed_lines))

    def test_the_reel_button_beside_live_is_found_and_the_reels_tab_is_not(self):
        chip_row = lines(("All", 90), ("Reels", 90), ("Reel", 230), ("Live", 230))
        self.assertEqual(screen.profile_reel_chip(chip_row), (100.0, 230.0))
        self.assertEqual(screen.profile_reel_chip(lines(("D Reel", 230), ("Live", 232))), (100.0, 230.0))
        self.assertIsNone(screen.profile_reel_chip(lines(("Reels", 90), ("Live", 90))))
        self.assertIsNone(screen.profile_reel_chip(lines(("Reel", 230), ("Groups", 230))))
        self.assertIsNone(screen.profile_reel_chip(lines(("Reel", 230), ("Live", 400))))

    def test_create_reel_taps_the_profiles_reel_button_when_there_is_no_create_reel(self):
        # The Daily Dispatch: the Page profile shows "Reel" and "Live" under its tabs, no "Create reel".
        profile = lines(("The Daily Dispatch", 500), ("followers", 560), ("All", 650), ("Reels", 650),
                        ("Reel", 760), ("Live", 760), ("Manage posts", 900))
        device = FakeDevice([profile])
        flows = Flows(device, lambda **e: None)
        picked = []

        async def tap_picture():
            return None

        async def pick(retap=None):
            picked.append(retap)

        with patch.object(flows, "_tap_profile_picture", tap_picture), patch.object(flows, "_pick_reel", pick):
            run(flows._compose_from_create_reel())
        self.assertEqual([a[1] for a in device.actions if a[0] == "tap"], [(100.0, 760.0)])
        self.assertEqual(picked, [None])   # never tapped again by a plain "Reel" match, which takes the Reels tab
        self.assertFalse(any(a[0] == "swipe" for a in device.actions))

    def processing_device(self, ready_at):
        """The picker, the editor, then Facebook's "Processing" over the editor until `ready_at` s, then the
        "New reel" composer with its caption field."""
        processing = [*toolbar("Next"), Line("Processing", (130.0, 615.0))]
        composer = [Line("New reel", (296.0, 100.0)), Line("Add a caption...", (100.0, 574.0)), *toolbar("Share now")]

        class Processing(FakeDevice):
            async def read(self):
                self.t += 0.3
                if self.screens:
                    return self.screens.pop(0)
                return composer if self.t >= ready_at else processing

        device = Processing([lines(("Gallery", 280)), toolbar("Next")])
        device.images = [toolbar_image()]
        return device

    def test_processing_after_next_is_waited_out_without_tapping_next_again(self):
        # profile_402: "Processing" stayed up past the 10 s wait; Next was tapped twice more and the job failed.
        device = self.processing_device(ready_at=150)
        run(Flows(device, lambda **e: None)._pick_reel())
        self.assertEqual(len([a for a in device.actions if a[0] == "tap"]), 2)   # the gallery cell, then Next once
        self.assertFalse(any(a[0] == "snapshot" for a in device.actions))

    def test_processing_that_never_ends_restarts_facebook_without_posting(self):
        # Late December 2026: the dialog stayed up on three phones and Back could not close it.
        device = self.processing_device(ready_at=10_000)
        with self.assertRaisesRegex(flows_module.ProcessingStuck, "still processing"):
            run(Flows(device, lambda **e: None)._pick_reel())
        self.assertEqual(len([a for a in device.actions if a[0] == "tap"]), 2)
        self.assertTrue(any(a[0] == "snapshot" and a[1].startswith("fail_reel_processing") for a in device.actions))
        self.assertEqual(device.actions.count(("restart_facebook",)), 1)
        snapshot = next(i for i, a in enumerate(device.actions) if a[0] == "snapshot")
        self.assertLess(snapshot, device.actions.index(("restart_facebook",)))  # the frozen dialog is kept first

    def test_a_refused_restart_over_frozen_processing_is_a_plain_failure_not_retried(self):
        device = self.processing_device(ready_at=10_000)

        def refuse():
            device.actions.append(("restart_facebook",))
            raise phone_device.PhoneError("force-stop refused")
        device.restart_facebook = refuse
        with self.assertRaisesRegex(StepFailed, "still processing") as failure:
            run(Flows(device, lambda **e: None)._pick_reel())
        self.assertNotIsInstance(failure.exception, flows_module.ProcessingStuck)

    def test_cleanup_restarts_facebook_over_a_frozen_processing_dialog_instead_of_backing(self):
        processing = [*toolbar("Next"), Line("Processing", (130.0, 615.0))]
        feed = lines(*self.FEED)

        class Frozen(FakeDevice):
            async def read(self):
                self.t += 0.3
                return feed if ("restart_facebook",) in self.actions else processing

        device = Frozen()
        device.images = [toolbar_image()]
        run(Flows(device, lambda **e: None).discard_until_feed())
        self.assertEqual(device.actions.count(("restart_facebook",)), 1)
        self.assertFalse([a for a in device.actions if a[0] in ("tap", "key")])

    def test_cleanup_restarts_facebook_once_over_a_reel_editor_back_cannot_leave(self):
        editor = toolbar("Next")
        feed = lines(*self.FEED)

        class Stuck(FakeDevice):
            async def read(self):
                self.t += 0.3
                return feed if ("restart_facebook",) in self.actions else editor

        device = Stuck()
        device.images = [toolbar_image()]
        run(Flows(device, lambda **e: None).discard_until_feed())
        self.assertEqual(device.actions.count(("restart_facebook",)), 1)
        self.assertEqual([a for a in device.actions if a[0] == "key"], [("key", phone_device.KEY_BACK)] * 2)

    INTRO = [Line("4:43", (60.0, 30.0)), Line("Skip", (540.0, 97.0)),
             Line("Introducing Feed specifically for", (288.0, 583.0)), Line("DailyVox", (288.0, 620.0)),
             Line("Interact as your Page within a dedicated", (288.0, 661.0)), Line("Back", (61.0, 1199.0)),
             Line("Next", (331.0, 1199.0))]

    def test_the_page_intro_is_a_known_pop_up_closed_with_skip(self):
        self.assertEqual(screen.interruption(self.INTRO), ("page feed intro", "tap", (540.0, 97.0)))
        no_skip = [line for line in self.INTRO if line.text != "Skip"]
        self.assertEqual(screen.interruption(no_skip), ("page feed intro", "back", None))
        self.assertEqual(screen.page_intro(self.INTRO), "DailyVox")

    def test_posting_skips_the_page_intro_on_the_way_to_the_feed(self):
        # DailyVox (profile_500): the intro was still up when the post opened Facebook, and the job failed on it.
        device = FakeDevice([self.INTRO, lines(*self.FEED)])
        run(Flows(device, lambda **e: None).discard_until_feed())
        self.assertEqual([a for a in device.actions if a[0] in ("tap", "key")], [("tap", (540.0, 97.0))])

    STEP_TWO = [Line("1:28", (60.0, 30.0)), Line("Skip", (540.0, 97.0)), Line("Follow", (288.0, 230.0)),
                Line("Choose Who You Keep Up With", (288.0, 535.0)),
                Line("See more useful content by following", (288.0, 580.0)), Line("Back", (61.0, 1199.0)),
                Line("Next", (331.0, 1199.0))]

    class StepDevice(FakeDevice):
        """Each tap moves on to the next screen; reads in between see the same screen."""

        async def read(self):
            self.t += 0.3
            return self.screens[0]

        async def tap(self, point):
            await super().tap(point)
            if len(self.screens) > 1:
                self.screens.pop(0)

    def test_the_page_intro_s_later_step_is_skipped_too(self):
        self.assertEqual(screen.interruption(self.STEP_TWO), ("page feed intro", "tap", (540.0, 97.0)))
        self.assertIsNone(screen.interruption([line for line in self.STEP_TWO if line.text != "Back"]))

    def test_the_whole_page_intro_is_skipped_on_the_way_to_the_feed_never_backed_through(self):
        # Maple Valley Report: Skip on the first step showed the second; Back there went back to the first, round
        # and round until the feed search gave up.
        device = self.StepDevice([self.INTRO, self.STEP_TWO, lines(*self.FEED)])
        run(Flows(device, lambda **e: None).discard_until_feed())
        self.assertEqual([a for a in device.actions if a[0] in ("tap", "key")],
                         [("tap", (540.0, 97.0)), ("tap", (540.0, 97.0))])

    def test_an_unknown_intro_step_over_the_feed_is_skipped_not_backed_through(self):
        step = [Line("Skip", (540.0, 97.0)), Line("Stay in the loop", (288.0, 535.0)),
                Line("Back", (61.0, 1199.0)), Line("Next", (331.0, 1199.0))]
        device = self.StepDevice([step, lines(*self.FEED)])
        run(Flows(device, lambda **e: None).discard_until_feed())
        self.assertEqual([a for a in device.actions if a[0] in ("tap", "key")], [("tap", (540.0, 97.0))])


class LaunchIntentTests(unittest.TestCase):
    class Client:
        def __init__(self, resolved, started="Starting: Intent { cmp=com.facebook.katana/.LoginActivity }"):
            self.resolved, self.started, self.calls = resolved, started, []

        def shell(self, serial, *command, timeout=None):
            self.calls.append(command)
            return self.resolved if command[0] == "cmd" else self.started

    def device(self, client):
        device = object.__new__(phone_device.PhoneDevice)
        device.client, device.serial, device.user_id = client, "PIXEL", 11
        return device

    def test_the_activity_android_resolves_is_started_in_the_account_s_user(self):
        client = self.Client("priority=0 preferredOrder=0 match=0x108000\ncom.facebook.katana/.LoginActivity\n")
        self.assertEqual(self.device(client).launch_facebook(), "com.facebook.katana/.LoginActivity")
        resolve, start = client.calls
        self.assertIn("11", resolve)
        self.assertEqual(start[:4], ("am", "start", "--user", "11"))
        self.assertEqual(start[-2:], ("-n", "com.facebook.katana/.LoginActivity"))

    def test_no_launcher_activity_or_a_refused_start_is_a_phone_error(self):
        with self.assertRaises(phone_device.PhoneError):
            self.device(self.Client("No activity found\n")).launch_facebook()
        with self.assertRaises(phone_device.PhoneError):
            self.device(self.Client("com.facebook.katana/.LoginActivity\n", "Error: Activity not started")).launch_facebook()


class UploadRecheckTests(unittest.TestCase):
    """The recheck of an unconfirmed reel: Facebook started afresh, the bar watched, the profile looked at."""

    FEED = lines(("facebook", 100), ("What's on your mind?", 200))
    UPLOADING = lines(("facebook", 100), ("Uploading reel... Keep Facebook open.", 300))

    def recheck(self, screens, look=None, tapped_ago=900.0, media_uri="content://media/44"):
        device = FakeDevice(screens)
        events, looked = [], []

        async def found(self_, item, at, waits, max_age, purpose):
            looked.append((waits, max_age, purpose))
            return 1
        with patch.object(Flows, "_look_for_post", look or found):
            result = run(job.run_recheck(device, PostItem("reel", "Mexican President Claudia Sheinbaum"),
                                         lambda **e: events.append(e), tapped_ago=tapped_ago, media_uri=media_uri))
        return result, device, events, looked

    def test_a_resumed_upload_that_shows_on_the_profile_is_published(self):
        # Charlene Pamela, December 2026: the bar showed for about 45 s after the new start, then the reel was up.
        result, device, events, looked = self.recheck([self.UPLOADING] * 25 + [self.FEED])
        self.assertEqual((result["status"], result["recheck"]), ("published", "found"))
        self.assertEqual(device.actions[0], ("restart_facebook",))
        self.assertEqual(device.actions.count(("restart_facebook",)), 1)  # no second restart inside the watch
        self.assertEqual(device.deleted, ["content://media/44"])
        waits, max_age, purpose = looked[0]
        self.assertEqual(purpose, "confirm")
        # Any post since the publish tap counts: Facebook may date the reel by the tap (15 min ago here).
        self.assertGreater(max_age, 15)
        self.assertFalse([a for a in device.actions if a[0] == "tap"])  # nothing was tapped on the way

    def test_an_upload_error_is_left_to_the_person_without_try_again(self):
        error = lines(("facebook", 100), ("Upload error. See details", 300))
        result, device, _, looked = self.recheck([error])
        self.assertEqual((result["status"], result["recheck"]), ("uncertain", "upload_error"))
        self.assertFalse([a for a in device.actions if a[0] == "tap"])
        self.assertEqual(looked, [])
        self.assertEqual(device.deleted, [])  # the video stays while Facebook may still need it

    def test_a_bar_that_never_goes_is_still_uploading(self):
        result, device, _, looked = self.recheck([self.UPLOADING])
        self.assertEqual((result["status"], result["recheck"]), ("uncertain", "still_uploading"))
        self.assertEqual(looked, [])
        self.assertLess(device.now(), job.RECHECK_UPLOAD_LIMIT_S + 30)

    def test_a_reel_missing_from_the_profile_stays_unconfirmed(self):
        async def missing(self_, item, at, waits, max_age, purpose):
            raise StepFailed("reel not confirmed: the post did not show on the profile after 3 looks")
        result, device, _, _ = self.recheck([self.FEED], look=missing)
        self.assertEqual((result["status"], result["recheck"]), ("uncertain", "not_found"))
        self.assertIn("did not show", result["reason"])
        self.assertEqual(device.deleted, [])

    def test_a_screen_with_neither_bar_nor_feed_still_looks_on_the_profile(self):
        result, _, events, looked = self.recheck([lines(("Loading", 300))])
        self.assertEqual(result["recheck"], "found")
        self.assertTrue(looked)
        self.assertIn("no upload bar seen", [e.get("note") for e in events])

    def test_a_stopped_account_is_reported_and_nothing_is_published(self):
        async def blocked(self_, item, at, waits, max_age, purpose):
            raise AccountBlocked("Facebook asks to confirm this account's identity",
                                 kind=flows_module.IDENTITY_VERIFICATION)
        result, _, _, _ = self.recheck([self.FEED], look=blocked)
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(result["account_block"], flows_module.IDENTITY_VERIFICATION)
