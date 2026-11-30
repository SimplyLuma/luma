# SPDX-License-Identifier: MPL-2.0
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from luma_beam_in import bridges, policy, settings  # noqa: E402
from luma_beam_in.bridges import spotify  # noqa: E402


def load(text: str, tv: bool = False) -> settings.ReceiverSettings:
    os.environ["LUMA_POSTURE"] = "tv" if tv else "desktop"
    with tempfile.NamedTemporaryFile("w", suffix=".conf", delete=False) as fh:
        fh.write(text)
    try:
        return settings.load([Path(fh.name)])
    finally:
        os.unlink(fh.name)


ROOM = "[receiver]\nroom-mode=true\nname=Living Room\n"
ROOM_CODE = "[receiver]\nroom-mode=true\nroom-code=4821\nname=Living Room\n"
EVERYONE = "[receiver]\nreach=everyone\nname=Desk\n"


class SpotifyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "state"
        self.state.mkdir()
        runtime = Path(self.tmp.name) / "run"
        runtime.mkdir()
        patcher = mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(runtime)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.runtime = runtime / "luma-beam-in"

    def cache_account(self):
        account = spotify.account_dir(self.state)
        account.mkdir(parents=True)
        (account / "credentials.json").write_text('{"username": "me"}')

    def argv(self, conf: str):
        s = load(conf)
        decision = policy.decide("spotify", s)
        self.assertTrue(decision.run)
        return s, decision, bridges.load("spotify").command(s, decision, self.state)

    def test_room_mode_uses_zeroconf_without_saving_credentials(self):
        with mock.patch.object(spotify, "AVAHI_SOCKET", Path(self.tmp.name) / "absent"):
            _, decision, argv = self.argv(ROOM)
        self.assertTrue(decision.open_lan)
        self.assertEqual(argv[0], "/usr/bin/librespot")
        self.assertEqual(argv[argv.index("--name") + 1], "Living Room")
        self.assertEqual(argv[argv.index("--device-type") + 1], "tv")
        self.assertEqual(argv[argv.index("--backend") + 1], "pulseaudio")
        self.assertIn("--disable-credential-cache", argv)
        self.assertNotIn("--disable-discovery", argv)
        self.assertEqual(argv[argv.index("--cache") + 1], str(self.state / "lan"))
        self.assertEqual(argv[argv.index("--zeroconf-backend") + 1], "libmdns")

    def test_room_mode_publishes_through_avahi_when_it_runs(self):
        sock = Path(self.tmp.name) / "avahi-socket"
        sock.touch()
        with mock.patch.object(spotify, "AVAHI_SOCKET", sock):
            _, _, argv = self.argv(ROOM)
        self.assertEqual(argv[argv.index("--zeroconf-backend") + 1], "avahi")

    def test_room_mode_ignores_a_cached_account(self):
        self.cache_account()
        _, _, argv = self.argv(ROOM)
        self.assertIn("--disable-credential-cache", argv)
        self.assertNotIn(str(spotify.account_dir(self.state)), argv)

    def test_own_account_runs_without_discovery(self):
        self.cache_account()
        for conf in (ROOM_CODE, EVERYONE):
            _, decision, argv = self.argv(conf)
            self.assertFalse(decision.open_lan)
            self.assertIn("--disable-discovery", argv)
            self.assertNotIn("--zeroconf-backend", argv)
            self.assertNotIn("--disable-credential-cache", argv)
            self.assertEqual(argv[argv.index("--cache") + 1], str(spotify.account_dir(self.state)))

    def test_no_cached_account_stays_idle(self):
        s = load(EVERYONE)
        decision = policy.decide("spotify", s)
        with self.assertRaises(SystemExit) as raised:
            spotify.command(s, decision, self.state)
        self.assertEqual(raised.exception.code, 0)
        recorded = json.loads((self.runtime / "spotify.json").read_text())
        self.assertEqual(recorded["state"], "idle")
        self.assertEqual(recorded["reason"], spotify.NO_ACCOUNT)
        self.assertFalse(recorded["open_lan"])

    def test_options(self):
        conf = ROOM + "[spotify]\nzeroconf-backend=libmdns\nzeroconf-port=5354\nbitrate=160\nextra-args=--initial-volume 30\n"
        _, _, argv = self.argv(conf)
        self.assertEqual(argv[argv.index("--zeroconf-backend") + 1], "libmdns")
        self.assertEqual(argv[argv.index("--zeroconf-port") + 1], "5354")
        self.assertEqual(argv[argv.index("--bitrate") + 1], "160")
        self.assertEqual(argv[-2:], ["--initial-volume", "30"])

    def test_bridge_switch_and_nobody(self):
        self.assertFalse(policy.decide("spotify", load(ROOM + "[bridges]\nspotify=false\n")).run)
        self.assertFalse(policy.decide("spotify", load("")).run)

    def test_watch(self):
        self.cache_account()
        self.argv(EVERYONE)
        self.assertEqual(spotify.watch("[INFO librespot_core::session] Authenticated as 'me' !"),
                         {"kind": "connect", "sender": "me"})
        load_line = "[INFO librespot_playback::player] Loading <Song> with Spotify URI <spotify:track:x>"
        self.assertEqual(spotify.watch(load_line), {"kind": "session", "mode": "audio"})
        self.assertIsNone(spotify.watch(load_line))
        self.assertEqual(spotify.watch("[INFO librespot_connect::spirc] device became inactive"),
                         {"kind": "idle"})
        self.assertIsNone(spotify.watch("[INFO librespot_connect::spirc] device became inactive"))
        self.assertIsNone(spotify.watch("[DEBUG librespot] unrelated"))

    def test_rejected_credentials_are_dropped(self):
        self.cache_account()
        self.argv(EVERYONE)
        event = spotify.watch("[ERROR librespot] could not initialize spirc: Login failed with reason: Bad credentials")
        self.assertEqual(event["kind"], "account")
        self.assertFalse(spotify.has_account(self.state))
        self.assertTrue((spotify.account_dir(self.state) / "credentials.rejected").exists())

    def test_sign_in_moves_credentials_after_authentication(self):
        fake = Path(self.tmp.name) / "librespot"
        log = Path(self.tmp.name) / "args"
        fake.write_text(f"""#!{sys.executable}
import json, os, sys, time
args = sys.argv[1:]
open({str(log)!r}, "w").write(json.dumps([args, os.environ.get("PATH"),
                                          "DBUS_SESSION_BUS_ADDRESS" in os.environ]))
print("Browse to: https://accounts.spotify.com/authorize?x=1", flush=True)
cache = args[args.index("--cache") + 1]
open(os.path.join(cache, "credentials.json"), "w").write("{{}}")
print("[INFO librespot_core::session] Authenticated as 'me' !", flush=True)
time.sleep(30)
""")
        fake.chmod(0o755)
        opened = Path(self.tmp.name) / "opened"
        opener = (sys.executable, "-c", f"import sys; open({str(opened)!r}, 'w').write(sys.argv[1])")
        with mock.patch.object(spotify, "LIBRESPOT", str(fake)), \
                mock.patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/x"}), \
                mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            code = spotify.sign_in(self.state, "Desk", opener=opener)
        self.assertEqual(code, 0)
        self.assertTrue(spotify.has_account(self.state))
        self.assertFalse((self.state / "sign-in" / "credentials.json").exists())
        self.assertEqual(opened.read_text(), "https://accounts.spotify.com/authorize?x=1")
        args, path, has_bus = json.loads(log.read_text())
        self.assertIn("--enable-oauth", args)
        self.assertIn("--disable-discovery", args)
        self.assertEqual(path, "/nonexistent")
        self.assertFalse(has_bus)
        self.assertEqual(spotify.sign_out(self.state), 0)
        self.assertFalse(spotify.has_account(self.state))


if __name__ == "__main__":
    unittest.main()
