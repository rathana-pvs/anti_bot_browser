import unittest
from unittest.mock import Mock, patch

import numpy as np

from skills.account_snapshot import capture, parse_followers, read_snapshot
from tasks.facebook_warming import FacebookWarmingTask

W, H = 1280, 800


def item(text, top, left=744, height=16):
    return {"text": text, "bounds": (left, top, left + 8 * len(text), top + height), "confidence": 0.99}


PAGE_HEADER = [item("News 429M", 196, height=32), item("1.2K likes • 3.4K followers", 236)]


class ParseFollowersTests(unittest.TestCase):
    def test_follower_formats(self):
        self.assertEqual(parse_followers("3K followers • 13 following"), 3000)
        self.assertEqual(parse_followers("1.2K likes • 3.4K followers"), 3400)
        self.assertEqual(parse_followers("12,345 followers"), 12345)
        self.assertEqual(parse_followers("1.5M followers"), 1_500_000)
        self.assertEqual(parse_followers("1 follower"), 1)
        self.assertEqual(parse_followers("950 followers"), 950)

    def test_no_follower_count(self):
        self.assertIsNone(parse_followers("500 friends"))
        self.assertIsNone(parse_followers("13 following"))
        self.assertIsNone(parse_followers(""))


class ReadSnapshotTests(unittest.TestCase):
    def test_a_page_header_gives_name_kind_and_followers(self):
        self.assertEqual(read_snapshot(PAGE_HEADER, W, H, "page"), {"name": "News 429M", "kind": "page", "followers": 3400})

    def test_a_personal_profile_with_friends_only_has_no_followers(self):
        snapshot = read_snapshot([item("Dara Sok", 196, height=32), item("500 friends", 236)], W, H, "personal")
        self.assertEqual(snapshot, {"name": "Dara Sok", "kind": "personal"})

    def test_text_that_is_not_the_header_gives_nothing(self):
        # A scrolled page: big text with no count line right under it.
        self.assertIsNone(read_snapshot([item("Breaking story today", 196, height=32), item("Read more", 300)], W, H, "page"))
        self.assertIsNone(read_snapshot([item("Manage Page", 196, height=32), item("3K followers", 236)], W, H, "page"))
        self.assertIsNone(read_snapshot([], W, H, None))

    def test_an_unknown_identity_is_left_out(self):
        self.assertIsNone(read_snapshot(PAGE_HEADER, W, H, "something")["kind"])


class CaptureTests(unittest.TestCase):
    def task(self):
        task = Mock()
        task.client.screenshot.return_value = np.zeros((H, W, 3), dtype=np.uint8)
        task.facebook_identity = "page"
        return task

    def test_reads_the_header_once(self):
        task = self.task()
        task.vision.read_text.return_value = PAGE_HEADER
        with patch("modules.reel_profile_readiness.browser_navigation_state", return_value="idle"):
            self.assertEqual(capture(task)["followers"], 3400)
        task.vision.read_text.assert_called_once()
        task.human.assert_not_called()

    def test_any_error_or_doubt_gives_none(self):
        task = self.task()
        task.vision.read_text.side_effect = RuntimeError("OCR worker down")
        with patch("modules.reel_profile_readiness.browser_navigation_state", return_value="idle"):
            self.assertIsNone(capture(task))
        with patch("modules.reel_profile_readiness.browser_navigation_state", return_value="loading"), \
                patch("skills.account_snapshot.time.sleep"):
            self.assertIsNone(capture(self.task()))  # still loading, and nothing readable on screen
        broken = self.task()
        broken.client.screenshot.side_effect = OSError("no display")
        self.assertIsNone(capture(broken))


class WarmingVisitTests(unittest.TestCase):
    def make_task(self, surface):
        task = FacebookWarmingTask.__new__(FacebookWarmingTask)
        task.profile_id = "profile_test"
        task.scroll_count = 1
        task.warming_options = {"surface": surface, "max_seconds": 60}
        task.client = Mock()
        task.client.is_running.return_value = True
        task.client.get_screen_dimensions.return_value = (W, H)
        task.human = Mock()
        task.verify_logged_in = Mock(return_value=True)
        task.session_check_status = "authenticated"
        task.select_and_open_warming_surface = Mock(return_value=(surface, surface, False, None))
        task.capture_evidence = Mock()
        task.log = Mock()
        task.set_stage = Mock()
        task.set_outcome = Mock(side_effect=lambda status, **_: status == "completed")
        return task

    def test_a_profile_visit_reads_the_header_and_still_completes_when_it_fails(self):
        task = self.make_task("profile")
        with patch("tasks.facebook_warming.capture_account_snapshot", side_effect=lambda t: None) as read, \
                patch("tasks.facebook_warming.time.sleep"):
            self.assertTrue(task.run())
        read.assert_called_once_with(task)
        self.assertEqual(task.set_outcome.call_args.args, ("completed",))

    def test_a_news_feed_visit_does_not_read_it(self):
        task = self.make_task("news_feed")
        with patch("tasks.facebook_warming.capture_account_snapshot") as read, \
                patch("tasks.facebook_warming.time.sleep"):
            self.assertTrue(task.run())
        read.assert_not_called()


if __name__ == "__main__":
    unittest.main()


def ocr(*rows):
    return [{"text": text, "bounds": bounds, "confidence": 1.0} for text, bounds in rows]


# Real readings of three warming screenshots (1920x1080), one with the page scrolled and two at the top.
FRONTLINE_AT_TOP = ocr(("Frontline Bulletin", (742, 675, 1006, 702)), ("0 followers · 0 following", (737, 710, 916, 732)),
                       ("!News & media website", (742, 737, 913, 751)), ("Followers", (834, 853, 908, 870)),
                       ("What's on your mind?", (1118, 928, 1287, 951)))
SIGNAL_WITH_COVER_TEXT = ocr(("THE", (847, 351, 1049, 426)), ("SIGN", (1072, 347, 1324, 425)),
                             ("The Signal", (738, 662, 908, 698)), ("0 followers • 0 following", (738, 701, 904, 720)),
                             ("Staying ahead of emerging movements.", (739, 724, 991, 742)), ("Followers", (823, 854, 893, 870)))
VERITAS_SCROLLED = ocr(("Veritas Media", (738, 234, 953, 268)), ("0 followers · 0 following", (737, 270, 918, 297)),
                       ("Truth. Context. Impact", (740, 298, 896, 318)), ("Followers", (831, 426, 912, 447)),
                       ("Veritas Media", (1100, 838, 1204, 859)), ("4h ·", (1099, 858, 1149, 881)))


class RealScreensTests(unittest.TestCase):
    def test_the_header_is_found_wherever_it_sits(self):
        for items, name in ((FRONTLINE_AT_TOP, "Frontline Bulletin"), (SIGNAL_WITH_COVER_TEXT, "The Signal"),
                            (VERITAS_SCROLLED, "Veritas Media")):
            with self.subTest(name=name):
                self.assertEqual(read_snapshot(items, 1920, 1080, "page"), {"name": name, "kind": "page", "followers": 0})

    def test_the_region_covers_a_header_low_on_the_screen(self):
        from skills.account_snapshot import header_region
        left, top, width, height = header_region(1920, 1080)
        for text, (x1, y1, x2, y2) in ((i["text"], i["bounds"]) for i in FRONTLINE_AT_TOP[:2] + VERITAS_SCROLLED[:2]):
            self.assertTrue(left <= x1 and x2 <= left + width and top <= y1 and y2 <= top + height, text)

    def test_the_followers_tab_alone_is_not_a_count(self):
        self.assertIsNone(read_snapshot(ocr(("Photos", (751, 830, 807, 849)), ("Followers", (834, 853, 908, 870))), 1920, 1080, "page"))


class ScrollToTopTests(unittest.TestCase):
    def task(self, *readings):
        task = Mock()
        task.client.screenshot.return_value = np.zeros((1080, 1920, 3), dtype=np.uint8)
        task.client.get_screen_dimensions.return_value = (1920, 1080)
        task.facebook_identity = "page"
        task.vision.read_text.side_effect = list(readings)
        return task

    def run_capture(self, task, state="idle"):
        with patch("modules.reel_profile_readiness.browser_navigation_state", return_value=state), \
                patch("skills.account_snapshot.time.sleep"):
            return capture(task)

    def test_a_visible_header_is_read_without_scrolling(self):
        task = self.task(FRONTLINE_AT_TOP)
        self.assertEqual(self.run_capture(task)["name"], "Frontline Bulletin")
        task.human.scroll.assert_not_called()

    def test_a_header_above_the_screen_is_read_after_one_scroll_to_the_top(self):
        task = self.task(ocr(("What's on your mind?", (1118, 300, 1287, 320))), FRONTLINE_AT_TOP)
        self.assertEqual(self.run_capture(task)["name"], "Frontline Bulletin")
        task.human.scroll.assert_called_once_with("up", notches=12)
        x, y = task.human.move_to.call_args.args
        self.assertGreater(x, 1920 * .36)  # over the page, not the sidebar
        self.assertEqual(task.vision.read_text.call_count, 2)

    def test_the_profile_address_is_copied_once_a_header_was_read(self):
        task = self.task(FRONTLINE_AT_TOP)
        task.client.get_current_url.return_value = "https://www.facebook.com/profile.php?id=61550000000001"
        self.assertEqual(self.run_capture(task)["profile_url"], "https://www.facebook.com/profile.php?id=61550000000001")

    def test_an_address_that_cannot_be_copied_leaves_the_reading_without_it(self):
        for broken in (OSError("no clipboard"), None):
            task = self.task(FRONTLINE_AT_TOP)
            if isinstance(broken, Exception):
                task.client.get_current_url.side_effect = broken
            else:
                task.client.get_current_url.return_value = broken
            snapshot = self.run_capture(task)
            self.assertEqual(snapshot["name"], "Frontline Bulletin")
            self.assertNotIn("profile_url", snapshot)

    def test_no_header_means_the_address_is_not_copied(self):
        task = self.task([], [])
        self.assertIsNone(self.run_capture(task))
        task.client.get_current_url.assert_not_called()

    def test_still_nothing_after_the_scroll_gives_none_and_scrolls_only_once(self):
        task = self.task([], [])
        self.assertIsNone(self.run_capture(task))
        task.human.scroll.assert_called_once()

    def test_a_header_shown_while_chrome_stays_loading_is_read(self):
        # Facebook can leave a request hanging, so Chrome's loading cross outlasts the drawn header.
        task = self.task(FRONTLINE_AT_TOP)
        self.assertEqual(self.run_capture(task, state="loading")["name"], "Frontline Bulletin")
        task.human.scroll.assert_not_called()
        self.assertEqual(task.client.screenshot.call_count, 9)  # one look a second for 8 s, then read

    def test_a_name_whose_box_overlaps_the_count_line_is_read(self):
        # Real OCR on a Page header: "Fat Frog" ends at 271, its count line starts at 269.
        items = [dict(text="Fat Frog", bounds=(724, 227, 863, 271)),
                 dict(text="23 followers • 0 following", bounds=(724, 269, 912, 292))]
        self.assertEqual(read_snapshot(items, 1920, 1080, "page"), {"kind": "page", "name": "Fat Frog", "followers": 23})

    def test_a_line_level_with_the_count_is_not_its_name(self):
        items = [dict(text="Fat Frog", bounds=(724, 270, 863, 290)),
                 dict(text="23 followers • 0 following", bounds=(724, 269, 912, 292))]
        self.assertIsNone(read_snapshot(items, 1920, 1080, "page"))

    def test_a_failing_scroll_never_raises(self):
        task = self.task([])
        task.human.scroll.side_effect = RuntimeError("xdotool gone")
        self.assertIsNone(self.run_capture(task))


class NamePiecesTests(unittest.TestCase):
    def test_a_name_split_into_pieces_is_joined(self):
        # Real reading: the cover's "THE EXPRESS" is bigger, and OCR split the name in two.
        items = ocr(("THE", (805, 302, 945, 360)), ("EXPRESS", (711, 373, 1237, 469)),
                    ("The", (740, 663, 817, 692)), ("Express Desk", (802, 660, 1022, 696)),
                    ("0 followers · 0 following", (737, 697, 916, 721)))
        self.assertEqual(read_snapshot(items, 1920, 1080, "page")["name"], "The Express Desk")

    def test_a_name_with_no_letters_keeps_only_the_follower_count(self):
        # A name in a script the browser shows as boxes reads as "000".
        items = ocr(("000", (743, 240, 800, 265)), ("66K followers • 18 following", (743, 276, 941, 294)))
        self.assertEqual(read_snapshot(items, 1920, 1080, "page"), {"kind": "page", "followers": 66000})

    def test_no_name_and_no_follower_count_gives_nothing(self):
        items = ocr(("000", (743, 240, 800, 265)), ("18 following", (743, 276, 900, 294)))
        self.assertIsNone(read_snapshot(items, 1920, 1080, "page"))


class PagesOnlyTests(unittest.TestCase):
    def test_a_personal_profile_or_unknown_account_is_not_read(self):
        for identity in ("personal", None):
            with self.subTest(identity=identity):
                task = Mock()
                task.facebook_identity = identity
                self.assertIsNone(capture(task))
                task.client.screenshot.assert_not_called()
                task.human.scroll.assert_not_called()
