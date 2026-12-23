"""A phone job's OCR model uses the thread count the backend gives it, so many phones share the CPU."""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(1, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from phone import device as device_module
from phone.device import DEFAULT_OCR_THREADS, PhoneDevice, ocr_threads


class Stop(Exception):
    pass


class OcrThreadsTest(unittest.TestCase):
    def test_the_backend_setting_is_used_and_a_missing_or_bad_one_keeps_the_default(self):
        for value, expected in (("2", 2), ("3", 3), ("4", 4), ("", DEFAULT_OCR_THREADS), ("x", DEFAULT_OCR_THREADS),
                                ("0", DEFAULT_OCR_THREADS), ("-1", DEFAULT_OCR_THREADS)):
            with self.subTest(value=value), patch.dict(os.environ, {"AUTOMATION_OCR_THREADS": value}):
                self.assertEqual(ocr_threads(), expected)
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(ocr_threads(), DEFAULT_OCR_THREADS)

    def test_opening_the_phone_loads_its_ocr_model_with_those_threads_and_logs_them(self):
        made, logged = [], []

        def create_reader(**kwargs):
            made.append(kwargs)
            return object()

        def stop(*_args):
            raise Stop()

        with tempfile.TemporaryDirectory() as folder:
            phone = PhoneDevice("SERIAL", 10, Path(folder), lambda **event: logged.append(event), client=object())
            with patch.dict(os.environ, {"AUTOMATION_OCR_THREADS": "2"}), \
                    patch.dict(sys.modules, {"av": sys.modules.get("av") or types.ModuleType("av")}), \
                    patch("engine.ocr_reader.create_reader", create_reader), \
                    patch.object(device_module.PhoneDevice, "_wake_into_user", stop):
                with self.assertRaises(Stop):
                    asyncio.run(phone.open())
        self.assertEqual(made, [{"requested_device": "cpu", "threads": 2}])
        self.assertIn({"event": "ocr", "threads": 2}, logged)


if __name__ == "__main__":
    unittest.main()
