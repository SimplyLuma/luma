from pathlib import Path
import json
import unittest

from luma_android import app_format

DATA = Path(__file__).resolve().parents[1] / "data"


class AppFormatHandler(unittest.TestCase):
    def test_drop_in_names_this_module(self):
        drop_in = json.loads((DATA / "app-format-handlers/android.json").read_text())
        self.assertEqual(drop_in["kind"], "android")
        self.assertEqual(drop_in["module"], app_format.__name__)
        self.assertEqual(drop_in["desktop_prefix"], app_format.DESKTOP_PREFIX)

    def test_handler_functions(self):
        for name in ("inspect", "install", "adopt", "remove", "removal_details", "launch_args", "desktop_id"):
            self.assertTrue(callable(getattr(app_format, name)), name)
        record = {"package": "org.example.App"}
        self.assertEqual(app_format.desktop_id(record), "waydroid.org.example.App.desktop")
        self.assertEqual(app_format.launch_args(record), ["luma-android", "launch", "org.example.App"])


if __name__ == "__main__":
    unittest.main()
