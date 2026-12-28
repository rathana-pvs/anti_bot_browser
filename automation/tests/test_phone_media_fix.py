"""Fragmented MP4s, which the phone's gallery lists as 00:00 long, are remuxed before they reach the phone."""

import asyncio
import os
import sys
import tempfile
import unittest
from fractions import Fraction

import av
import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(1, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from phone import job  # noqa: E402
from phone.flows import StepFailed  # noqa: E402
from phone.media_fix import is_fragmented_mp4, remux_to_plain_mp4  # noqa: E402


def write_video(path, fragmented):
    options = {"movflags": "frag_keyframe+empty_moov+default_base_moof"} if fragmented else {}
    with av.open(path, "w", format="mp4", options=options) as out:
        stream = out.add_stream("mpeg4", rate=10)
        stream.width, stream.height, stream.pix_fmt = 64, 64, "yuv420p"
        stream.time_base = Fraction(1, 10)
        for i in range(20):
            frame = av.VideoFrame.from_ndarray(np.full((64, 64, 3), i * 10, np.uint8), format="rgb24")
            frame.pts = i
            for packet in stream.encode(frame):
                out.mux(packet)
        for packet in stream.encode():
            out.mux(packet)


def frames(path):
    with av.open(path) as source:
        return sum(1 for packet in source.demux(video=0) if packet.size)


class Flows:
    def __init__(self, device):
        self.device = device
        self.events = []

    def log(self, **event):
        self.events.append(event)


class Device:
    def __init__(self):
        self.pushed = []

    def put_media(self, path, name):
        self.pushed.append((path, name, is_fragmented_mp4(path), os.path.exists(path)))
        return "content://agent/media/1"


class MediaFixTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.fragmented = os.path.join(self.dir.name, "frag.mp4")
        self.plain = os.path.join(self.dir.name, "plain.mp4")
        write_video(self.fragmented, fragmented=True)
        write_video(self.plain, fragmented=False)

    def test_detects_fragmented_files_only(self):
        self.assertTrue(is_fragmented_mp4(self.fragmented))
        self.assertFalse(is_fragmented_mp4(self.plain))
        junk = os.path.join(self.dir.name, "junk.mp4")
        with open(junk, "wb") as handle:
            handle.write(b"\x00\x00\x00\x02xx")
        self.assertFalse(is_fragmented_mp4(junk))
        self.assertFalse(is_fragmented_mp4(os.path.join(self.dir.name, "missing.mp4")))

    def test_remux_keeps_every_frame_in_a_plain_mp4(self):
        out = remux_to_plain_mp4(self.fragmented)
        self.addCleanup(os.unlink, out)
        self.assertFalse(is_fragmented_mp4(out))
        self.assertEqual(frames(out), 20)
        self.assertTrue(is_fragmented_mp4(self.fragmented))  # the upload is left untouched

    def test_job_pushes_a_plain_copy_and_removes_it(self):
        device = Device()
        flows = Flows(device)
        asyncio.run(job._put_media(flows, self.fragmented))
        (pushed, name, fragmented, existed), = device.pushed
        self.assertNotEqual(pushed, self.fragmented)
        self.assertTrue(name.endswith(".mp4"))
        self.assertFalse(fragmented)
        self.assertTrue(existed)
        self.assertFalse(os.path.exists(pushed))
        self.assertIn("remuxed", flows.events[0]["action"])

    def test_job_pushes_a_plain_file_as_it_is(self):
        device = Device()
        asyncio.run(job._put_media(Flows(device), self.plain))
        self.assertEqual(device.pushed[0][0], self.plain)

    def test_a_broken_fragmented_file_fails_the_job_before_posting(self):
        broken = os.path.join(self.dir.name, "broken.mp4")
        with open(broken, "wb") as handle:
            handle.write(b"\x00\x00\x00\x10moof" + b"\x00" * 8)
        device = Device()
        with self.assertRaisesRegex(StepFailed, "fragmented MP4"):
            asyncio.run(job._put_media(Flows(device), broken))
        self.assertEqual(device.pushed, [])


if __name__ == "__main__":
    unittest.main()
