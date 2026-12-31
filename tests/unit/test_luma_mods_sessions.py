# SPDX-License-Identifier: Apache-2.0
"""Mobile shells in the generic engine: presentations, shared paths, session trial, scoped settings."""

import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from luma_mods import builtin_engine as engine
from luma_mods import desktops, session_scope, session_trial, sessions


def record(name: str, files: list[dict], presentations: list[str] | None = None) -> dict:
    value = {"name": name, "kind": "desktop", "title": name.replace("-", " ").title(),
             "layers": {"sysext": {"path": f"/var/lib/luma/mods/available/{name}.raw",
                                   "enable": f"/etc/extensions/{name}.raw", "sha256": "0" * 64, "files": files}},
             "desktop": {"sessions": [f"/usr/share/wayland-sessions/{name}.desktop"], "desktop_names": [name]},
             "units": [], "dbus_names": [], "data": [], "user_data": [], "state_directories": []}
    if presentations is not None:
        value["presentations"] = presentations
    return value


def kwin(package: str = "kwin-6.6.4-1.fc44.x86_64", sha: str = "a" * 64) -> dict:
    return {"path": "/usr/bin/kwin_wayland", "type": "file", "mode": "0755", "uid": 0, "gid": 0,
            "sha256": sha, "package": package}


class Engine(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.records: dict[str, dict] = {}
        self.enabled: set[str] = set()
        for patch in (mock.patch.object(engine, "names", lambda: sorted(self.records)),
                      mock.patch.object(engine, "load", lambda name: self.records[name]),
                      mock.patch.object(engine, "load_or_offer", lambda name: self.records[name]),
                      mock.patch.object(engine, "enabled", lambda manifest: manifest["name"] in self.enabled),
                      mock.patch.object(engine, "held", lambda manifest: False),
                      mock.patch.object(engine, "EXPERIENCE", root / "experience"),
                      mock.patch.object(engine, "SHELL_STATE", root / "no-shell-state"),
                      mock.patch.object(engine, "PAUSED", root / "paused"),
                      mock.patch.object(engine, "_read_json", lambda path, limit=1 << 20: json.loads(
                          Path(path).read_text()) if Path(path).is_file() else None)):
            patch.start()
            self.addCleanup(patch.stop)
        self.experience = root / "experience"

    def test_the_device_presentation_comes_from_the_boot_profile(self):
        for written, expected in (("", "desktop"), ("mobile\n", "mobile"), ("handheld", "mobile"),
                                  ("tablet", "tablet"), ("tv", "desktop"), ("toaster", "desktop")):
            with self.subTest(written=written):
                self.experience.write_text(written)
                self.assertEqual(engine.device_presentation(), expected)

    def test_only_a_handheld_narrows_the_list_to_shells(self):
        """Every device hint the boot profile reads, from the hardware up to the listing. An ARM laptop
        (device tree chassis "laptop", with or without DMI) lists the desktop Mods. The person's
        presentation-mode setting is a shell layout choice and is not an input: the service has no user."""
        source = Path(__file__).resolve().parents[2] / "src/luma-shell-state"
        spec = importlib.util.spec_from_file_location("luma_shell_state", source / "luma_shell_state.py")
        state = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(state)
        self.records = {name: record(name, []) for name in ("cinnamon", "cosmic", "kde-plasma")}
        self.records["plasma-mobile"] = record("plasma-mobile", [], ["mobile", "tablet"])
        desktop_mods = ["cinnamon", "cosmic", "kde-plasma"]
        everything = desktop_mods + ["plasma-mobile"]
        # (experience, /etc/luma-device-class, DMI chassis_type, DT chassis-type) -> listed
        cases = (
            (None, None, None, b"laptop\0", desktop_mods),       # Snapdragon laptop, device tree only
            (None, None, b"10\n", b"laptop\0", desktop_mods),   # same with SMBIOS Notebook
            (None, None, b"31\n", None, desktop_mods),          # Convertible
            (None, None, b"9\n", None, desktop_mods),           # Laptop
            (None, None, None, None, desktop_mods),             # nothing declared
            (b"tv\n", None, None, b"laptop\0", desktop_mods),   # TV is a posture over desktop
            (None, b"tv\n", None, None, desktop_mods),
            (None, None, b"32\n", None, everything),            # Detachable: tablet lists both
            (None, None, None, b"tablet\0", everything),
            (b"tablet\n", None, None, b"laptop\0", everything),
            (None, None, None, b"handset\0", ["plasma-mobile"]),
            (None, b"handheld\n", None, None, ["plasma-mobile"]),
            (b"handheld\n", None, b"10\n", b"laptop\0", ["plasma-mobile"]),
        )
        states = dict.fromkeys(self.records, "removed")
        user_settings = mock.MagicMock(side_effect=AssertionError("user settings read"))
        for experience, device_class, dmi, dt, expected in cases:
            with self.subTest(experience=experience, device_class=device_class, dmi=dmi, dt=dt), \
                    tempfile.TemporaryDirectory() as directory, \
                    mock.patch.object(engine, "describe", lambda name: {"name": name, "state": states[name]}), \
                    mock.patch.object(engine, "current", lambda: None), \
                    mock.patch.dict("sys.modules", {"gi": user_settings, "gi.repository": user_settings}), \
                    mock.patch("subprocess.run", user_settings), \
                    mock.patch("subprocess.check_output", user_settings):
                root = Path(directory)
                for name, value in (("run/luma/experience", experience), ("etc/luma-device-class", device_class),
                                    ("sys/class/dmi/id/chassis_type", dmi),
                                    ("sys/firmware/devicetree/base/chassis-type", dt)):
                    if value is not None:
                        (root / name).parent.mkdir(parents=True, exist_ok=True)
                        (root / name).write_bytes(value)
                # Boot: luma-presentation-profile writes /run/luma/experience from the same hints.
                self.experience.write_text(state.read_presentation_profile(root) + "\n")
                self.assertEqual([mod["name"] for mod in engine.listing(desktops=True)["mods"]], expected)
                # No boot profile written: the engine reads the hints through luma-shell-state itself.
                self.experience.unlink()
                fallback = mock.Mock(read_presentation_profile=lambda: state.read_presentation_profile(root))
                with mock.patch.object(engine, "SHELL_STATE", source), \
                        mock.patch.dict("sys.modules", {"luma_shell_state": fallback}):
                    self.assertEqual([mod["name"] for mod in engine.listing(desktops=True)["mods"]], expected)

    def test_a_phone_lists_mobile_shells_and_a_tablet_lists_both(self):
        self.records = {"kde-plasma": record("kde-plasma", []),
                        "plasma-mobile": record("plasma-mobile", [], ["mobile", "tablet"])}
        states = {"kde-plasma": "removed", "plasma-mobile": "removed"}
        with mock.patch.object(engine, "describe", lambda name: {"name": name, "state": states[name]}), \
                mock.patch.object(engine, "current", lambda: None):
            for profile, expected in (("desktop", ["kde-plasma"]), ("mobile", ["plasma-mobile"]),
                                      ("tablet", ["kde-plasma", "plasma-mobile"])):
                with self.subTest(profile=profile):
                    self.experience.write_text(profile)
                    listed = engine.listing(desktops=True)
                    self.assertEqual([mod["name"] for mod in listed["mods"]], expected)
                    self.assertEqual(listed["presentation"], profile)
            # One that is on stays listed anywhere, so it can be turned off.
            states["kde-plasma"] = "installed"
            self.experience.write_text("mobile")
            self.assertEqual([mod["name"] for mod in engine.listing(desktops=True)["mods"]],
                             ["kde-plasma", "plasma-mobile"])

    def test_the_same_file_of_the_same_build_is_shared(self):
        self.records = {"kde-plasma": record("kde-plasma", [kwin()]),
                        "plasma-mobile": record("plasma-mobile", [kwin()], ["mobile", "tablet"])}
        self.enabled = {"kde-plasma"}
        self.assertEqual(engine.layer_conflicts(self.records["plasma-mobile"], "plasma-mobile"), ([], []))

    def test_other_bytes_or_another_build_conflict(self):
        for theirs in (kwin(sha="b" * 64), kwin(package="kwin-6.6.3-1.fc44.x86_64"), {**kwin(), "mode": "0700"},
                       {**kwin(), "package": ""}):
            with self.subTest(theirs=theirs):
                self.records = {"kde-plasma": record("kde-plasma", [theirs]),
                                "plasma-mobile": record("plasma-mobile", [kwin()])}
                self.enabled = {"kde-plasma"}
                titles, clashes = engine.layer_conflicts(self.records["plasma-mobile"], "plasma-mobile")
                self.assertEqual(titles, ["Kde Plasma"])
                self.assertEqual(clashes, ["/usr/bin/kwin_wayland (kde-plasma)"])
        self.enabled = set()  # off: nothing to conflict with
        self.assertEqual(engine.layer_conflicts(self.records["plasma-mobile"], "plasma-mobile"), ([], []))

    def test_records_without_content_are_not_compared(self):
        legacy = {"path": "/usr/bin/kwin_wayland", "type": "file", "mode": "0755"}
        self.records = {"kde-plasma": record("kde-plasma", [legacy]), "plasma-mobile": record("plasma-mobile", [kwin()])}
        self.enabled = {"kde-plasma"}
        self.assertEqual(engine.layer_conflicts(self.records["plasma-mobile"], "plasma-mobile"), ([], []))

    def test_turning_off_a_paused_mod_drops_its_download_and_trial(self):
        root = Path(self.directory.name)
        self.records = {"phosh": record("phosh", [])}
        (root / "paused").mkdir()
        (root / "paused/phosh.json").write_text('{"mod": "phosh"}')
        state = root / "state"
        with mock.patch.object(engine, "STATE", state), mock.patch.object(engine, "LOCK", state / "lock"), \
                mock.patch.object(engine, "JOURNAL", state / "transaction.json"), \
                mock.patch.object(engine, "REQUEST", state / "request.json"), \
                mock.patch.object(engine, "recover", lambda: None), \
                mock.patch.object(engine, "drop_download") as drop, \
                mock.patch.object(engine.mod_refs, "offer", lambda name: {"name": name}), \
                mock.patch.object(session_trial, "STATE", root / "trial"), mock.patch.object(session_trial, "run"):
            session_trial.arm("phosh")
            result = engine.transact("phosh", "remove")
        self.assertEqual(result["result"], "done")
        drop.assert_called_once_with("phosh")
        self.assertFalse((root / "paused").exists())
        self.assertFalse((root / "trial/untried/phosh").exists())
        self.assertFalse((root / "trial/failures/phosh.json").exists())

    def test_a_pause_is_a_turn_off_that_keeps_the_download(self):
        manifest = record("phosh", [])
        paused = engine.new_record("phosh", "remove", False, manifest=manifest, pause="its shell did not answer")
        self.assertEqual((paused["pause"], paused["reason"]), (True, "its shell did not answer"))
        self.assertNotIn("pause", engine.new_record("phosh", "reinstall", False, manifest=manifest, pause="x"))
        journal = mock.Mock(record={**paused, "mod": "phosh"})
        with mock.patch.object(engine, "forget_sessions", lambda manifest: []), \
                mock.patch.object(engine, "drop_download") as drop, \
                mock.patch.object(engine.mod_refs, "offer", lambda name: {"name": name}):
            engine.finish(journal, manifest)
        drop.assert_not_called()
        self.assertEqual(engine.paused("phosh")["reason"], "its shell did not answer")

    def test_turning_a_desktop_off_leaves_no_trial_records(self):
        manifest = record("hyprland", [])
        state = Path(self.directory.name) / "session-trial"
        with mock.patch.object(session_trial, "STATE", state), mock.patch.object(session_trial, "run"):
            session_trial.arm("hyprland")
            self.assertTrue((state / "untried/hyprland").exists())
            journal = mock.Mock(record={**engine.new_record("hyprland", "remove", False, manifest=manifest),
                                        "mod": "hyprland"})
            with mock.patch.object(engine, "forget_sessions", lambda manifest: []), \
                    mock.patch.object(engine.mod_refs, "offer", lambda name: None), \
                    mock.patch.object(engine.mod_refs, "fetched", lambda name: False):
                engine.finish(journal, manifest)
        self.assertFalse(state.exists())

    def test_turning_one_desktop_off_keeps_another_ones_trial(self):
        state = Path(self.directory.name) / "session-trial"
        with mock.patch.object(session_trial, "STATE", state), mock.patch.object(session_trial, "run"):
            session_trial.arm("hyprland")
            session_trial.arm("phosh")
            session_trial.disarm("hyprland")
        self.assertEqual(sorted(str(path.relative_to(state)) for path in state.rglob("*")),
                         ["failures", "failures/phosh.json", "untried", "untried/phosh"])

    def test_a_pause_keeps_the_trial_count(self):
        manifest = record("phosh", [])
        state = Path(self.directory.name) / "session-trial"
        with mock.patch.object(session_trial, "STATE", state), mock.patch.object(session_trial, "run"):
            session_trial.arm("phosh")
            journal = mock.Mock(record={**engine.new_record("phosh", "remove", False, manifest=manifest,
                                                            pause="its shell did not answer"), "mod": "phosh"})
            with mock.patch.object(engine, "forget_sessions", lambda manifest: []):
                engine.finish(journal, manifest)
        self.assertTrue((state / "failures/phosh.json").exists())


class Model(unittest.TestCase):
    def test_the_listing_carries_the_presentation(self):
        text = json.dumps({"schema": desktops.SCHEMA, "presentation": "mobile",
                           "mods": [{"name": "phosh", "title": "Phosh", "state": "paused"}]})
        listing = desktops.parse_listing(text)
        found, _transaction = listing
        self.assertTrue(listing.shells)
        self.assertTrue(found[0].paused)
        self.assertIn("didn't start twice", desktops.status_words(found[0], False))
        self.assertFalse(desktops.parse_listing(json.dumps({"schema": desktops.SCHEMA})).shells)

    def test_the_use_sheet_says_what_happens(self):
        question, line = desktops.use_words("Phosh")
        self.assertEqual(question, "Use Phosh now?")
        self.assertIn("Your apps will close", line)
        self.assertEqual(desktops.use_words(desktops.PRAIRIE)[0], "Go back to Prairie?")


class UnderLumaHold(unittest.TestCase):
    """Desktops that change under open apps are sessions of their own, and nobody signs in to them."""

    def test_a_desktop_started_ahead_is_not_a_sign_in(self):
        from luma_mods import session_trial as trial
        values = {"Class": "user", "Type": "wayland", "User": "1000", "Service": "gdm-password"}
        self.assertTrue(trial.is_sign_in(values))
        self.assertFalse(trial.is_sign_in({**values, "Service": "luma-desktop"}))

    def test_only_the_persons_own_session_is_ended_there(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(sessions, "HOLD_SEAT", Path(folder) / "seat"), \
                mock.patch.object(sessions, "run", return_value=mock.Mock(returncode=0, stdout="")) as ran, \
                mock.patch.object(engine, "run", return_value=mock.Mock(returncode=0)):
            (Path(folder) / "seat").write_text("uid\t1000\ndesk\tkde\n")
            sessions.end_session(os.getuid())
            ran.assert_not_called()
            (Path(folder) / "seat").write_text(f"uid\t{os.getuid()}\ndesk\tkde\n")
            sessions.end_session(os.getuid())
            ran.assert_called_once_with(sessions.HOLD_CONTROLLER, "signout", check=False)

    def test_a_desktop_in_use_there_counts_as_in_use(self):
        with tempfile.TemporaryDirectory() as folder:
            for desk, name, used in (("gnome", "gnome", True), ("prairie", "gnome", False), ("kde", "kde-plasma", True)):
                with self.subTest(desk=desk):
                    manifest = {"name": name, "kind": engine.DESKTOP, "desktop": {"sessions": ["/usr/share/wayland-sessions/x.desktop"]}}
                    shown = "Id=7\nUser=1000\nScope=session-7.scope\nClass=user\nType=wayland\nState=active\nDesktop=\n"
                    with mock.patch.object(engine, "run", side_effect=[mock.Mock(stdout="7 1000 ann seat0\n"), mock.Mock(stdout=shown)]), \
                            mock.patch.object(engine, "session_desktops", return_value=({"luma-hold/" + desk, "gnome"}, set())):
                        self.assertEqual(engine.desktop_sessions(manifest), ["7"] if used else [])


class Trial(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.notices = Path(self.directory.name) / "mod-notices"
        for patch in (mock.patch.object(session_trial, "STATE", Path(self.directory.name)),
                      mock.patch.object(session_trial, "NOTICES", self.notices)):
            patch.start()
            self.addCleanup(patch.stop)
        self.sessions_set: list[tuple[int, str]] = []
        self.paused: list[str] = []
        self.ended: list[str] = []
        self.answers = True
        self.trials = session_trial.Trials(
            set_session=lambda uid, name: self.sessions_set.append((uid, name)),
            provider_answers=lambda uid, session, stem: self.answers,
            pause=lambda mod, reason: self.paused.append(mod) or True,
            end_session=self.ended.append, titles=lambda mod: "Phosh")
        with mock.patch.object(session_trial, "run"):
            session_trial.arm("phosh")

    def notice(self) -> str:
        return json.loads((self.notices / "1000.json").read_text())["text"]

    def test_a_sign_in_that_went_on_with_prairie_under_open_apps_is_not_ended(self):
        self.answers = False
        for held in (True, False):
            self.trials.held = lambda uid, held=held: held
            self.trials.session_new("4", 1000, "phosh", "phosh", 0.0)
            self.trials.tick(session_trial.ANSWER_AT_MOST + 1)
            # nor is what the person chose taken from them, or counted: luma-hold does that
            self.assertEqual(self.sessions_set, [] if held else [(1000, "gnome")])
            self.assertEqual(self.ended, [] if held else ["4"])
            self.assertEqual((self.notices / "1000.json").exists(), not held)

    def test_one_left_soon_under_open_apps_is_no_failure_either(self):
        self.answers, self.trials.held = False, lambda uid: True
        for number in range(3):
            self.quick(str(number), "phosh", number * 20)
        self.assertEqual((self.sessions_set, self.paused), ([], []))

    def test_a_desktop_left_out_is_tried_again_when_it_is_chosen_or_turned_on(self):
        marks = Path(self.directory.name) / "hold"
        marks.mkdir()
        me = os.getuid()
        def mark():
            for name in (f"{me}.failed-kde", "4242.failed-kde", f"{me}.failed-cosmic"):
                (marks / name).write_text("version 1\nversion 1\n")
        def left():
            return sorted(path.name for path in marks.iterdir())
        with mock.patch.object(sessions, "HOLD_MARKS", marks), mock.patch.object(session_trial, "run"), \
                mock.patch.object(sessions, "set_session"), mock.patch.object(sessions, "session_name", return_value="plasma"):
            mark()
            self.assertTrue(desktops.left_out("kde-plasma", str(marks)))
            sessions.use("kde-plasma", me)
            self.assertEqual(left(), sorted(["4242.failed-kde", f"{me}.failed-cosmic"]))
            self.assertFalse(desktops.left_out("kde-plasma", str(marks)))
            for change in (session_trial.arm, session_trial.disarm):
                mark()
                change("kde-plasma")
                self.assertEqual(left(), [f"{me}.failed-cosmic"])
        (marks / f"{me}.failed-cosmic").write_text("version 1\n")
        self.assertFalse(desktops.left_out("cosmic", str(marks)))

    def test_turning_it_off_leaves_no_trial_state(self):
        root = Path(self.directory.name)
        self.assertTrue((root / "untried/phosh").exists())
        session_trial.disarm("phosh")
        self.assertFalse((root / "untried/phosh").exists())
        self.assertFalse((root / "failures/phosh.json").exists())

    def test_the_last_desktop_off_drops_the_per_person_records(self):
        root = Path(self.directory.name) / "state"
        with mock.patch.object(session_trial, "STATE", root), mock.patch.object(session_trial, "run"):
            session_trial.arm("phosh")
            session_trial.arm("kde-plasma")
            (root / "1000.json").write_text('{"last": "phosh"}')
            (root / "notices").mkdir()  # where they were before, unreadable for the person
            self.notices.mkdir()
            (self.notices / "1000.json").write_text('{"mod": "kde-plasma"}')
            session_trial.disarm("phosh")
            self.assertTrue((root / "1000.json").exists())
            self.assertTrue((self.notices / "1000.json").exists())
            session_trial.disarm("kde-plasma")
            self.assertFalse(root.exists())
            self.assertFalse(self.notices.exists())

    def test_the_person_can_read_the_note(self):
        # /var/lib/luma/mods is for root alone: a note in it never reached anyone.
        data = Path(session_trial.__file__).parents[1] / "data"
        self.assertIn("ConditionPathExists=/var/lib/luma/mod-notices/%U.json",
                      (data / "luma-mod-session-notice.service").read_text())
        for module in (session_trial, session_scope):
            self.assertIn('"LUMA_MODS_NOTICES", "/var/lib/luma/mod-notices"', Path(module.__file__).read_text())
        self.trials.session_new("3", 1000, "phosh", "phosh", 0)
        self.trials.session_removed("3", 5)
        self.assertEqual((self.notices / "1000.json").stat().st_mode & 0o777, 0o644)
        self.assertEqual(self.notices.stat().st_mode & 0o005, 0o005)

    def test_the_note_is_asked_for_in_words_gdbus_takes_and_kept_until_shown(self):
        self.notices.mkdir(exist_ok=True)
        (self.notices / f"{os.getuid()}.json").write_text('{"id": "a1", "mod": "phosh", "text": "-Phosh did not start."}')
        seen = Path(self.directory.name) / "state"
        answers = [mock.Mock(returncode=1, stderr="no name")] * 3 + [mock.Mock(returncode=0, stderr="")]
        with mock.patch.object(session_scope, "NOTICES", self.notices), \
                mock.patch.object(session_scope, "NOTICE_RETRY", 0), \
                mock.patch.object(session_scope, "state_root", return_value=seen), \
                mock.patch.object(session_scope.subprocess, "run", side_effect=answers) as run:
            self.assertFalse(session_scope.notice())
            self.assertFalse((seen / "notice-seen").exists())
            self.assertTrue(session_scope.notice())
            self.assertFalse(session_scope.notice())  # once
        words = run.call_args.args[0]
        words = words[words.index("org.freedesktop.Notifications.Notify") + 1:]
        self.assertEqual([word for word in words if word.startswith("-")], [])

    def test_a_first_start_still_loading_from_a_slow_disk_gets_more_time(self):
        self.answers, busy = False, [True]
        self.trials.loading = lambda: busy[0]
        self.trials.session_new("4", 1000, "phosh", "phosh", 0)
        self.trials.tick(95)
        self.assertEqual(self.ended, [])
        self.answers = True
        self.trials.tick(130)
        self.assertEqual((self.ended, self.sessions_set), ([], []))
        self.answers = False
        self.trials.session_new("5", 1001, "phosh", "phosh", 200)
        self.trials.tick(200 + session_trial.ANSWER_AT_MOST)
        self.assertEqual(self.ended, ["5"])

    def test_the_disk_is_busy_when_programs_wait_for_it(self):
        pressure = Path(self.directory.name) / "io"
        with mock.patch.object(session_trial, "IO_PRESSURE", pressure):
            self.assertFalse(session_trial.disk_busy())
            for value, busy in (("78.10", True), ("2.00", False)):
                pressure.write_text(f"some avg10={value} avg60=1.00 avg300=0.10 total=1\nfull avg10=99.00 avg60=0 avg300=0 total=1\n")
                self.assertEqual(session_trial.disk_busy(), busy)

    def test_a_shell_that_answers_for_a_minute_passes(self):
        self.trials.session_new("3", 1000, "phosh", "phosh", 0)
        self.trials.tick(30)
        self.trials.tick(61)
        self.trials.session_removed("3", 3600)
        self.assertEqual(self.sessions_set, [])
        self.assertFalse((Path(self.directory.name) / "untried/phosh").exists())

    def test_a_session_that_ends_first_goes_back_to_prairie_then_pauses(self):
        self.trials.session_new("3", 1000, "phosh", "phosh", 0)
        self.trials.session_removed("3", 5)
        self.assertEqual(self.sessions_set, [(1000, "gnome")])
        self.assertIn("didn't start, so you're back in Prairie. Nothing was removed.", self.notice())
        self.assertEqual(self.paused, [])
        self.trials.session_new("4", 1000, "phosh", "phosh", 100)
        self.trials.session_removed("4", 104)
        self.assertEqual(self.paused, ["phosh"])
        self.assertIn("paused", self.notice())

    def test_a_shell_that_never_answers_is_ended(self):
        self.answers = False
        self.trials.session_new("3", 1000, "phosh", "phosh", 0)
        self.trials.tick(60)
        self.assertEqual(self.sessions_set, [])
        self.trials.tick(91)
        self.assertEqual((self.sessions_set, self.ended), ([(1000, "gnome")], ["3"]))

    def quick(self, session: str, mod: str | None, started: float, lasted: float = 8) -> None:
        """A sign-in to MOD that is left again after a few seconds, watched as the service does."""
        self.trials.session_new(session, 1000, mod, mod or "gnome", started)
        self.trials.tick(started + 1)
        self.trials.session_removed(session, started + lasted)

    def test_switching_away_soon_from_a_shell_that_came_up_is_not_a_failure(self):
        for number, mod in enumerate(["phosh", None, "phosh", None, "phosh", "phosh", None, "phosh", "phosh"]):
            self.quick(str(number), mod, number * 20)
        self.assertEqual((self.sessions_set, self.paused), ([], []))
        self.assertFalse((self.notices / "1000.json").exists())
        self.assertTrue((Path(self.directory.name) / "untried/phosh").exists())  # still on trial

    def test_a_shell_that_comes_up_and_falls_over_each_time_goes_back_to_prairie(self):
        self.quick("3", "phosh", 0)
        self.quick("4", "phosh", 20)
        self.assertEqual(self.sessions_set, [])
        self.quick("5", "phosh", 40)
        self.assertEqual((self.sessions_set, self.paused), ([(1000, "gnome")], []))
        for number in range(3):
            self.quick(f"a{number}", "phosh", 100 + number * 20)
        self.assertEqual(self.paused, ["phosh"])

    def test_a_session_is_asked_often_only_until_it_answers(self):
        self.answers = False
        self.trials.session_new("3", 1000, "phosh", "phosh", 0)
        self.trials.tick(1)
        self.assertTrue(self.trials.starting(1))
        self.answers = True
        self.trials.tick(2)
        self.assertFalse(self.trials.starting(2))

    def test_prairie_and_later_sessions_are_not_trials_but_crash_loops_count(self):
        self.trials.session_new("3", 1000, "phosh", "phosh", 0)
        self.trials.tick(61)
        self.trials.session_removed("3", 500)
        self.trials.session_new("5", 1000, "phosh", "phosh", 600)  # same shell again: no trial
        self.trials.session_removed("5", 610)
        self.assertEqual(self.sessions_set, [])
        self.trials.session_new("6", 1000, "phosh", "phosh", 700)
        self.trials.session_removed("6", 705)  # the second short one in a row
        self.assertEqual(self.sessions_set, [(1000, "gnome")])
        self.trials.session_new("7", 1000, None, "gnome", 800)
        self.trials.session_removed("7", 801)
        self.assertEqual(self.sessions_set, [(1000, "gnome")])


class FakeDconf:
    def __init__(self, values: dict[str, str]):
        self.values = dict(values)

    def dump(self, directory: str) -> str:
        sections: dict[str, list[str]] = {}
        for key, value in sorted(self.values.items()):
            if key.startswith(directory):
                parent, _sep, name = key[len(directory):].rpartition("/")
                sections.setdefault(parent or "/", []).append(f"{name}={value}")
        return "".join(f"[{section}]\n" + "\n".join(lines) + "\n\n" for section, lines in sections.items())

    def read(self, key: str) -> str:
        return self.values.get(key, "")

    def reset(self, path: str) -> None:
        for key in [key for key in self.values if key == path or (path.endswith("/") and key.startswith(path))]:
            del self.values[key]

    def load(self, text: str) -> None:
        section = ""
        for line in text.splitlines():
            if line.startswith("["):
                section = "/" + line[1:-1].strip("/") + "/"
            elif "=" in line:
                key, value = line.split("=", 1)
                self.values[section + key] = value


class ScopedSettings(unittest.TestCase):
    PRAIRIE = {"/sm/puri/phosh/favorites": "['a']", "/org/gnome/desktop/a11y/screen-reader": "false",
               "/org/gnome/shell/favorite-apps": "['tide']"}

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        (root / "share/phosh").mkdir(parents=True)
        (root / "share/phosh/session-scoped-settings").write_text(
            "/sm/puri/phosh/\n/org/gnome/desktop/a11y/screen-reader\n/org/gnome/shell/\n")
        (root / "share/phosh/session-defaults.ini").write_text("[sm/puri/phosh/lockscreen]\nshuffle=true\n")
        for patch in (mock.patch.object(session_scope, "MODS", root / "share"),
                      mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(root / "state")})):
            patch.start()
            self.addCleanup(patch.stop)
        self.state = root / "state/luma/mods/phosh"

    def test_prairie_comes_back_exactly(self):
        dconf = FakeDconf(self.PRAIRIE)
        self.assertEqual(session_scope.scoped_paths("phosh"), ["/org/gnome/desktop/a11y/screen-reader", "/sm/puri/phosh/"])
        session_scope.start("phosh", dconf, session="7")
        self.assertEqual(dconf.values, {"/sm/puri/phosh/lockscreen/shuffle": "true",
                                        "/org/gnome/shell/favorite-apps": "['tide']"})
        dconf.values["/sm/puri/phosh/favorites"] = "['b']"
        dconf.values["/org/gnome/desktop/a11y/screen-reader"] = "true"
        session_scope.end("phosh", dconf)
        self.assertEqual(dconf.values, self.PRAIRIE)
        self.assertFalse((self.state / "session-scope.json").exists())
        session_scope.start("phosh", dconf, session="8")  # the shell's own values next time
        self.assertEqual(dconf.values["/sm/puri/phosh/favorites"], "['b']")
        self.assertEqual(dconf.values["/org/gnome/desktop/a11y/screen-reader"], "true")

    def test_an_unfinished_restore_is_finished_once_its_session_is_gone(self):
        dconf = FakeDconf(self.PRAIRIE)
        session_scope.start("phosh", dconf, session="7")
        dconf.values["/sm/puri/phosh/favorites"] = "['b']"
        self.assertEqual(session_scope.restore(dconf, alive=lambda session: True), [])
        self.assertEqual(session_scope.restore(dconf, alive=lambda session: False), ["phosh"])
        self.assertEqual(dconf.values, self.PRAIRIE)

    def test_nothing_to_scope_is_inert(self):
        dconf = FakeDconf(self.PRAIRIE)
        self.assertFalse(session_scope.start("kde-plasma", dconf, session="7"))
        self.assertFalse(session_scope.end("kde-plasma", dconf))
        self.assertEqual(dconf.values, self.PRAIRIE)


class SessionCommand(unittest.TestCase):
    def test_prairie_and_a_turned_on_mod_name_their_sessions(self):
        self.assertEqual(sessions.session_name("Prairie"), "gnome")
        manifest = record("phosh", [])
        with mock.patch.object(engine, "load", lambda name: manifest), \
                mock.patch.object(engine, "enabled", lambda manifest: True), \
                mock.patch.object(sessions.os.path, "exists", lambda path: True):
            self.assertEqual(sessions.session_name("phosh"), "phosh")
        with mock.patch.object(engine, "load", lambda name: manifest), \
                mock.patch.object(engine, "enabled", lambda manifest: False):
            with self.assertRaisesRegex(sessions.SessionError, "is off"):
                sessions.session_name("phosh")

    def test_a_person_asks_the_mods_service(self):
        listing = json.dumps({"schema": desktops.SCHEMA, "presentation": "tablet", "mods": [
            {"name": "phosh", "title": "Phosh", "state": "installed",
             "sessions": ["phosh"]}]})
        refused = mock.Mock(side_effect=engine.EngineError("That Mod is not part of this version of Luma"))
        with mock.patch.object(engine, "load", refused), mock.patch.object(sessions.os, "geteuid", lambda: 1000), \
                mock.patch.object(sessions, "list_desktops", lambda: listing), \
                mock.patch.object(sessions.os.path, "exists", lambda path: True):
            self.assertEqual(sessions.session_name("phosh"), "phosh")
            with self.assertRaisesRegex(sessions.SessionError, "not a desktop or shell"):
                sessions.session_name("cosmic")
        with mock.patch.object(engine, "load", refused), mock.patch.object(sessions.os, "geteuid", lambda: 0):
            with self.assertRaisesRegex(sessions.SessionError, "not a desktop or shell"):
                sessions.session_name("phosh")

    def end(self, gnome: bool):
        calls = []

        def bridge(*args, **_kwargs):
            calls.append(args)
            return mock.Mock(returncode=0 if gnome else 1)

        def host(*args, **_kwargs):
            calls.append(args)
            return mock.Mock(returncode=0, stdout="42\n")

        with mock.patch.object(engine, "run", bridge), mock.patch.object(sessions, "run", host), \
                mock.patch.object(sessions.pwd, "getpwuid", lambda uid: mock.Mock(pw_name="ann")):
            self.assertTrue(sessions.end_session(1000))
        return calls

    def test_the_service_signs_the_person_out(self):
        calls = self.end(gnome=True)
        self.assertEqual(len(calls), 1)
        self.assertIn("--machine=ann@.host", calls[0])
        self.assertIn("--auto-start=no", calls[0])

    def test_a_session_without_gnomes_manager_is_ended_by_logind(self):
        self.assertEqual(self.end(gnome=False)[-1], ("loginctl", "terminate-session", "42"))


if __name__ == "__main__":
    unittest.main()
