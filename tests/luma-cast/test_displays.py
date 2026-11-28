# SPDX-License-Identifier: MPL-2.0
import unittest

from luma_cast import displays


def state(modes_builtin=None, second=True):
    modes_builtin = modes_builtin or [("2880x1800@120", 2880, 1800, 120.0, [1.0, 1.5, 2.0], True),
                                      ("1920x1200@60", 1920, 1200, 60.0, [1.0, 1.25], False),
                                      ("1920x1080@60", 1920, 1080, 60.0, [1.0, 1.25], False),
                                      ("1280x720@60", 1280, 720, 60.0, [1.0], False)]
    monitors = [(("eDP-1", "LEN", "Panel", "1"),
                 [(m[0], m[1], m[2], m[3], 2.0, m[4], {"is-current": m[5]}) for m in modes_builtin],
                 {"is-builtin": True, "display-name": "Built-in display"})]
    logical = [(0, 0, 2.0, 0, True, [("eDP-1", "LEN", "Panel", "1")], {})]
    if second:
        monitors.append((("HDMI-1", "DEL", "U27", "2"),
                         [("2560x1440@60", 2560, 1440, 60.0, 1.0, [1.0], {"is-current": True})], {}))
        logical.append((1440, 0, 1.0, 0, False, [("HDMI-1", "DEL", "U27", "2")], {}))
    return displays.parse_state((7, monitors, logical, {"layout-mode": 1, "supports-changing-layout-mode": True}))


class DisplaysTest(unittest.TestCase):
    def test_choose_mode_prefers_receiver_aspect(self):
        s = state()
        mode = displays.choose_mode_for_receiver(s.monitors["eDP-1"], 1920, 1080)
        self.assertEqual((mode.width, mode.height), (1920, 1080))

    def test_no_change_when_aspect_already_matches(self):
        s = state()
        self.assertIsNone(displays.choose_mode_for_receiver(s.monitors["eDP-1"], 2880, 1800))

    def test_optimized_layout_keeps_neighbour_adjacent(self):
        s = state()
        mode = displays.choose_mode_for_receiver(s.monitors["eDP-1"], 1920, 1080)
        logical, props = displays.optimized_arguments(s, "eDP-1", mode)
        builtin = next(lm for lm in logical if lm[5][0][0] == "eDP-1")
        hdmi = next(lm for lm in logical if lm[5][0][0] == "HDMI-1")
        width = round(1920 / builtin[2])
        self.assertEqual(hdmi[0], builtin[0] + width)
        self.assertEqual(props["layout-mode"], 1)

    def test_snapshot_roundtrip_and_match(self):
        s = state()
        snap = displays.snapshot(s)
        self.assertTrue(displays.snapshot_matches(snap, s))
        self.assertTrue(displays.snapshot_equals_state(snap, s))
        logical, props = displays.apply_arguments_from_snapshot(snap)
        self.assertEqual(logical[0][5][0], ("eDP-1", "2880x1800@120", {}))
        self.assertFalse(displays.snapshot_matches(snap, state(second=False)))

    def test_extend_places_virtual_right_of_primary_and_shifts_others(self):
        s = state()
        s.monitors["Meta-0"] = displays.Monitor("Meta-0", "MetaVendor", "Virtual remote monitor", "0x1",
                                                [displays.Mode("1920x1080@60", 1920, 1080, 60.0, 1.0, [1.0], True, True)],
                                                False, "Virtual")
        s.logical.append(displays.LogicalMonitor(4000, 0, 1.0, 0, False, ["Meta-0"]))
        logical, _ = displays.extend_arguments(s, "Meta-0")
        virtual = next(lm for lm in logical if lm[5][0][0] == "Meta-0")
        hdmi = next(lm for lm in logical if lm[5][0][0] == "HDMI-1")
        self.assertEqual((virtual[0], virtual[1]), (1440, 0))
        self.assertEqual(hdmi[0], 1440 + 1920)

    def test_excluded_monitors_do_not_break_matching(self):
        s = state()
        snap = displays.snapshot(s)
        snap["exclude"] = ["Meta-0"]
        s.monitors["Meta-0"] = displays.Monitor("Meta-0", "V", "V", "1", [], False, "V")
        self.assertTrue(displays.snapshot_matches(snap, s))
        self.assertTrue(displays.excluded_present(snap, s))

    def test_letterbox(self):
        self.assertEqual(displays.letterbox(1920, 1200, 1920, 1080), (96, 0, 1728, 1080))
        self.assertEqual(displays.letterbox(1920, 1080, 1920, 1080), (0, 0, 1920, 1080))


if __name__ == "__main__":
    unittest.main()
