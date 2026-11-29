# SPDX-License-Identifier: Apache-2.0
import threading
import unittest
import xml.etree.ElementTree as ElementTree
from pathlib import Path
from unittest import mock

try:
    from gi.repository import GLib
    from luma_android.service import Service
except (ImportError, ValueError):
    GLib = None
    Service = None


def power_change(mode):
    return GLib.Variant("(sa{sv}as)", (
        "org.gnome.Mutter.DisplayConfig", {"PowerSaveMode": GLib.Variant("i", mode)}, []))


SCHEMA = Path(__file__).resolve().parents[1] / "data" / "org.projectluma.android.gschema.xml"


class ScreenOffFreezeSetting(unittest.TestCase):
    def test_the_option_is_an_opt_in_user_setting(self):
        schema = ElementTree.parse(SCHEMA).getroot().find("schema")
        self.assertEqual(schema.get("id"), "org.projectluma.android")
        key = schema.find("key[@name='screen-off-freeze']")
        self.assertEqual(key.get("type"), "b")
        self.assertEqual(key.findtext("default").strip(), "false")


@unittest.skipIf(Service is None, "packaged runtime provides PyGObject")
class ScreenOffFreeze(unittest.TestCase):
    def service(self, session="RUNNING", container="RUNNING", enabled=True):
        service = Service.__new__(Service)
        service.android_settings = mock.Mock()
        service.android_settings.get_boolean.side_effect = lambda key: (
            key == "screen-off-freeze" and enabled)
        service.screen_lock = threading.Lock()
        service.screen_pending = None
        service.screen_worker = None
        service.frozen_for_screen = False
        service.engine = mock.Mock()
        service.engine.status.return_value = {"session": session, "container": container}
        return service

    def signal(self, service, mode):
        service.on_display_power_changed(None, None, None, None, None, power_change(mode))
        worker = service.screen_worker
        if worker is not None:
            worker.join(5)

    @mock.patch("luma_android.service.fp6_gate_closed", return_value=False)
    @mock.patch("luma_android.service.container_lifecycle")
    def test_display_off_freezes_and_display_on_thaws(self, lifecycle, _gate):
        service = self.service()
        self.signal(service, 3)
        self.signal(service, 3)
        lifecycle.assert_called_once_with("Freeze")
        self.assertTrue(service.frozen_for_screen)
        self.signal(service, 0)
        self.assertEqual(lifecycle.call_args_list, [mock.call("Freeze"), mock.call("Unfreeze")])
        self.assertFalse(service.frozen_for_screen)

    @mock.patch("luma_android.service.fp6_gate_closed", return_value=False)
    @mock.patch("luma_android.service.container_lifecycle")
    def test_nothing_is_frozen_while_the_option_is_off(self, lifecycle, _gate):
        service = self.service(enabled=False)
        self.signal(service, 3)
        self.signal(service, 0)
        lifecycle.assert_not_called()
        service.engine.status.assert_not_called()

    @mock.patch("luma_android.service.fp6_gate_closed", return_value=False)
    @mock.patch("luma_android.service.container_lifecycle")
    def test_turning_the_option_off_thaws_what_it_froze(self, lifecycle, _gate):
        service = self.service()
        self.signal(service, 3)
        service.android_settings.get_boolean.side_effect = lambda key: False
        service.on_screen_off_freeze_changed(service.android_settings, "screen-off-freeze")
        service.screen_worker and service.screen_worker.join(5)
        self.assertEqual(lifecycle.call_args_list, [mock.call("Freeze"), mock.call("Unfreeze")])
        self.assertFalse(service.frozen_for_screen)

    @mock.patch("luma_android.service.fp6_gate_closed", return_value=False)
    @mock.patch("luma_android.service.container_lifecycle")
    def test_a_stopped_or_already_frozen_runtime_is_left_alone(self, lifecycle, _gate):
        for session, container in (("STOPPED", "STOPPED"), ("RUNNING", "FROZEN")):
            with self.subTest(session=session, container=container):
                service = self.service(session, container)
                self.signal(service, 3)
                self.signal(service, 0)
                lifecycle.assert_not_called()
                service.engine.start_session.assert_not_called()

    @mock.patch("luma_android.service.fp6_gate_closed", return_value=False)
    @mock.patch("luma_android.service.container_lifecycle")
    def test_other_display_properties_are_ignored(self, lifecycle, _gate):
        service = self.service()
        service.on_display_power_changed(None, None, None, None, None, GLib.Variant(
            "(sa{sv}as)", ("org.gnome.Mutter.DisplayConfig",
                           {"ApplyMonitorsConfigAllowed": GLib.Variant("b", True)}, [])))
        self.assertIsNone(service.screen_worker)
        service.engine.status.assert_not_called()
        lifecycle.assert_not_called()

    @mock.patch("luma_android.service.fp6_gate_closed", return_value=False)
    @mock.patch("luma_android.service.container_lifecycle")
    def test_a_failed_freeze_is_retried_on_the_next_screen_off(self, lifecycle, _gate):
        import subprocess
        service = self.service()
        lifecycle.side_effect = [subprocess.CalledProcessError(1, "gdbus"), None]
        with self.assertLogs(level="WARNING"):
            self.signal(service, 3)
        self.assertFalse(service.frozen_for_screen)
        self.signal(service, 0)
        self.assertEqual(lifecycle.call_count, 1)
        self.signal(service, 3)
        self.assertTrue(service.frozen_for_screen)


if __name__ == "__main__":
    unittest.main()
