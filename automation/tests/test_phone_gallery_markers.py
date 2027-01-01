"""A phone out of gallery markers is fixed through su and the media saved again."""

from __future__ import annotations

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(1, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from backend.services import android_files
from phone.device import GalleryMarkersFull, PhoneDevice, PhoneError


def _device(results):
    device = object.__new__(PhoneDevice)
    device.client, device.serial = object(), "R3CM40PSWKZ"
    names = []

    def once(path, name):
        names.append(name)
        result = results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result
    device._put_media_once = once
    return device, names


class GalleryMarkersTest(unittest.TestCase):
    def test_fixed_through_su_and_saved_under_a_fresh_name(self):
        device, names = _device([GalleryMarkersFull("full"), "content://media/1"])
        with patch.object(android_files, "turn_gallery_markers_off", return_value=True) as fix:
            self.assertEqual(device.put_media("/tmp/a.mp4", "job_abc.mp4"), "content://media/1")
        fix.assert_called_once_with(device.client, "R3CM40PSWKZ")
        self.assertEqual(names, ["job_abc.mp4", "job_abc_2.mp4"])

    def test_without_su_the_cause_is_explained(self):
        device, names = _device([GalleryMarkersFull("full")])
        with patch.object(android_files, "turn_gallery_markers_off", return_value=False):
            with self.assertRaises(PhoneError) as error:
                device.put_media("/tmp/a.mp4", "job_abc.mp4")
        self.assertEqual(str(error.exception), android_files.MARKERS_FULL)
        self.assertEqual(names, ["job_abc.mp4"])

    def test_still_full_after_the_fix_is_reported_once(self):
        device, names = _device([GalleryMarkersFull("full"), GalleryMarkersFull("full")])
        with patch.object(android_files, "turn_gallery_markers_off", return_value=True):
            with self.assertRaises(PhoneError) as error:
                device.put_media("/tmp/a.mp4", "job_abc.mp4")
        self.assertEqual(str(error.exception), android_files.MARKERS_FULL)
        self.assertEqual(len(names), 2)


if __name__ == "__main__":
    unittest.main()
