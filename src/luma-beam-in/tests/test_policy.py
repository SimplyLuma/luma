# SPDX-License-Identifier: MPL-2.0
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from luma_beam_in import policy, settings  # noqa: E402
from luma_beam_in.bridges import airplay, dlna  # noqa: E402


def load(text: str, tv: bool = False) -> settings.ReceiverSettings:
    os.environ["LUMA_POSTURE"] = "tv" if tv else "desktop"
    with tempfile.NamedTemporaryFile("w", suffix=".conf", delete=False) as fh:
        fh.write(text)
    try:
        return settings.load([Path(fh.name)])
    finally:
        os.unlink(fh.name)


class PolicyTest(unittest.TestCase):
    def test_default_is_off(self):
        s = load("")
        self.assertEqual(s.reach, "nobody")
        for bridge in policy.ADMISSION:
            self.assertFalse(policy.decide(bridge, s).run, bridge)

    def test_tv_defaults_to_room_mode_open(self):
        s = load("", tv=True)
        self.assertTrue(s.room_mode)
        for bridge in policy.ADMISSION:
            d = policy.decide(bridge, s)
            self.assertTrue(d.run and d.open_lan and not d.code, bridge)

    def test_tv_with_reach_nobody_is_off(self):
        s = load("[receiver]\nreach=nobody\n", tv=True)
        self.assertFalse(s.room_mode)
        self.assertFalse(policy.decide("airplay", s).run)

    def test_room_code_gates_open_discovery(self):
        s = load("[receiver]\nroom-mode=true\nroom-code=4821\n")
        self.assertEqual(policy.decide("airplay", s).code, "4821")
        self.assertFalse(policy.decide("airplay", s).open_lan)
        self.assertFalse(policy.decide("dlna", s).run)
        self.assertTrue(policy.decide("spotify", s).run)
        self.assertFalse(policy.decide("spotify", s).open_lan)

    def test_everyone_outside_room_mode_asks(self):
        s = load("[receiver]\nreach=everyone\nask-first=false\n")
        self.assertTrue(s.ask_first)
        self.assertEqual(policy.decide("airplay", s).code, "random")
        self.assertFalse(policy.decide("dlna", s).run)
        self.assertFalse(policy.decide("youtube", s).open_lan)

    def test_bridge_switch(self):
        s = load("[receiver]\nroom-mode=true\n[bridges]\nairplay=false\n")
        self.assertFalse(policy.decide("airplay", s).run)
        self.assertTrue(policy.decide("dlna", s).run)

    def test_bad_values(self):
        s = load("[receiver]\nreach=sideways\nroom-code=12345\n")
        self.assertEqual((s.reach, s.room_code), ("nobody", ""))


class BridgeArgsTest(unittest.TestCase):
    def test_airplay_args(self):
        s = load("[receiver]\nroom-mode=true\nroom-code=4821\nname=Living Room\n")
        argv = airplay.command(s, policy.decide("airplay", s), Path("/state"))
        self.assertEqual(argv[:4], ["/usr/bin/uxplay", "-n", "Living Room", "-nh"])
        self.assertIn("-pin4821", argv)
        self.assertIn("-fs", argv)
        s = load("[receiver]\nreach=my-devices\n")
        argv = airplay.command(s, policy.decide("airplay", s), Path("/state"))
        self.assertIn("-pin", argv)
        self.assertNotIn("-fs", argv)

    def test_airplay_watch(self):
        self.assertEqual(airplay.watch("*** CLIENT MUST NOW ENTER PIN = \"0417\" AS AIRPLAY PASSWORD"),
                         {"kind": "code", "code": "0417", "label": "AirPlay"})

    def test_dlna_config_disables_media_server(self):
        s = load("[receiver]\nroom-mode=true\nname=TV\n")
        text = dlna.config_text(s)
        self.assertIn("[Playbin]\nenabled=true\ntitle=TV", text)
        self.assertIn("[MediaExport]\nenabled=false", text)
        with tempfile.TemporaryDirectory() as tmp:
            argv = dlna.command(s, policy.decide("dlna", s), Path(tmp))
            self.assertEqual(argv[:2], ["/usr/bin/rygel", "--config"])
            self.assertTrue(Path(argv[2]).is_file())


if __name__ == "__main__":
    unittest.main()
