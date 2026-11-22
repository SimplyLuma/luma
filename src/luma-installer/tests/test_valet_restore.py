"""Valet's "Restoring from your other devices" (ADR-054): words, states, --restore, closing when done."""
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from luma_installer import valet_restore  # noqa: E402
from luma_installer.valet_restore import RestoreController, RestoreModel  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = json.loads((ROOT / "tests/fixtures/valet-restore.json").read_text())


class RestoreModelTests(unittest.TestCase):
    def setUp(self):
        self.model = RestoreModel(FIXTURE["rows"], FIXTURE["devices"])
        self.rows = {r.name: r for r in self.model.rows()}

    def test_summary(self):
        self.assertEqual(self.model.summary(), "From Dell XPS 14 · 6 apps · you can use this ThinkPad while it works.")

    def test_rows_as_designed(self):
        kiln = self.rows["Kiln"]
        self.assertEqual((kiln.line, kiln.side, kiln.fraction, kiln.dimmed), (None, "180 of 410 MB", 0.44, False))
        diskord = self.rows["Diskord"]
        self.assertEqual((diskord.line, diskord.side, diskord.fraction), (None, "Installing…", 0.2))
        tide = self.rows["Tide"]
        self.assertEqual((tide.line, tide.ready, tide.fraction, tide.dimmed), ("Ready", True, None, False))
        self.assertEqual((self.rows["Recipe Box"].line, self.rows["Recipe Box"].dimmed), ("Waiting", True))
        mixer = self.rows["Studio Mixer"]
        self.assertEqual((mixer.line, mixer.dimmed), ("Not available for this device · x86 only", True))

    def test_progress_words(self):
        row = RestoreModel.row
        self.assertEqual(row({"app": "a", "state": "restoring", "progress": 0.5, "bytes": 3_000_000_000}).side, "1.5 of 3.0 GB")
        self.assertEqual(row({"app": "a", "state": "restoring", "progress": None, "bytes": None}).side, "Bringing over its data")
        self.assertEqual(row({"app": "a", "state": "installing", "progress": None}).fraction, 0.0)
        self.assertEqual(row({"app": "a", "state": "failed", "reason": ""}).line, "Couldn’t be installed")

    def test_sources(self):
        rows = [dict(FIXTURE["rows"][0]), dict(FIXTURE["rows"][1], **{"from": "pixel"})]
        devices = FIXTURE["devices"] + [{"device": "pixel", "name": "Pixel 9"}]
        self.assertTrue(RestoreModel(rows, devices).summary().startswith("From Dell XPS 14 and Pixel 9 · 2 apps"))
        self.assertTrue(RestoreModel(rows, []).summary().startswith("From your other devices · 2 apps · you can use this device"))

    def test_notification_words(self):
        done = [dict(r, state="ready") for r in FIXTURE["rows"][:5]] + [FIXTURE["rows"][5]]
        self.assertEqual(RestoreModel(done, FIXTURE["devices"]).done_notification(),
                         ("Your apps are here", "5 apps from Dell XPS 14 are ready to use."))


class _Page:
    def __init__(self):
        self.models, self.wanted = [], None

    def update(self, model):
        self.models.append(model)

    def bring_wanted_into_view(self):
        pass


class _Source:
    fixture = {}

    def __init__(self, answers):
        self.answers = list(answers)

    def read(self, done):
        done(RestoreModel(self.answers.pop(0), FIXTURE["devices"]))

    def close(self):
        pass


class RestoreControllerTests(unittest.TestCase):
    def test_closes_to_a_notification_once_everything_is_done(self):
        pending = FIXTURE["rows"]
        done = [dict(r, state="ready") if r["state"] in {"restoring", "installing", "waiting"} else r for r in pending]
        finished = []
        controller = RestoreController(_Page(), finished=finished.append, source=_Source([pending, done, done]))
        self.assertEqual(finished, [])
        controller.refresh()
        self.assertEqual(len(finished), 1)
        controller.refresh()
        self.assertEqual(len(finished), 1, "told once")

    def test_opened_when_nothing_is_left_stays_open(self):
        finished = []
        RestoreController(_Page(), finished=finished.append, source=_Source([[dict(FIXTURE["rows"][1])]]))
        self.assertEqual(finished, [])


class RestoreRoutingTests(unittest.TestCase):
    def test_main_and_command_line(self):
        from luma_installer import installer
        with mock.patch.object(installer.InstallerApplication, "run", autospec=True, return_value=0) as run:
            self.assertEqual(installer.main(["--restore", "org.example.Kiln"]), 0)
            self.assertEqual(run.call_args.args[1][1:], ["--restore", "org.example.Kiln"])
            self.assertEqual(installer.main(["--restore"]), 0)
            self.assertEqual(run.call_args.args[1][1:], ["--restore"])
        app = installer.InstallerApplication.__new__(installer.InstallerApplication)
        opened = []
        command = mock.Mock()
        command.get_arguments.return_value = ["luma-install", "--restore", "org.example.Kiln"]
        with mock.patch.object(installer.InstallerApplication, "open_restore", lambda self, app_id=None: opened.append(app_id)), \
                mock.patch.dict("os.environ", {}, clear=False) as env:
            env.pop("LUMA_VALET_FIXTURE", None)
            installer.InstallerApplication.do_command_line(app, command)
            command.get_arguments.return_value = ["luma-install", "--restore"]
            installer.InstallerApplication.do_command_line(app, command)
        self.assertEqual(opened, ["org.example.Kiln", None])


if __name__ == "__main__":
    unittest.main()
