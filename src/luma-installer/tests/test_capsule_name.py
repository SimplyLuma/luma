# SPDX-License-Identifier: Apache-2.0
"""A capsule's name: a leftover is cleared, a live or opening capsule is joined."""
from __future__ import annotations

import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from luma_installer import capsule_name, launcher  # noqa: E402

NAME = "luma-run-fixture"
RECORD = {"format": "rpm", "sha256": "f" * 64, "application_id": "fixture", "image": "localhost/fixture",
          "command": "/usr/bin/fixture"}

# Podman as far as a launch uses it. A name is a folder, so taking it is atomic;
# its state file is missing while only the storage knows the container.
PODMAN = r'''#!/bin/sh
echo "$*" >> "$FAKE/calls"
taken="$FAKE/luma-run-fixture"
case "$1 $2" in
"container inspect")
    [ -e "$taken/state" ] && [ "$(cat "$taken/state")" != removing ] || { echo 'Error: no such container' >&2; exit 125; }
    [ "$(cat "$taken/state")" = running ] && echo true || echo false ;;
"run --rm")
    if ! mkdir "$taken" 2>/dev/null; then
        [ "$(cat "$taken/state" 2>/dev/null)" != removing ] || {
            echo 'Error: name "luma-run-fixture" is in use: container already exists' >&2; exit 125; }
        echo 'Error: creating container storage: the container name "luma-run-fixture" is already in use by 0123. You have to remove that container to be able to reuse that name: that name is already in use by an external entity, or use --replace to instruct Podman to do so.' >&2
        exit 125
    fi
    sleep 0.3; echo created > "$taken/state"
    sleep 0.2; echo running > "$taken/state"
    echo started >> "$FAKE/started"
    sleep "${FAKE_LIFE:-0.1}"; rm -r "$taken" ;;
"exec luma-run-fixture") echo joined >> "$FAKE/joined" ;;
rm\ *)
    [ -z "$FAKE_STUCK" ] || exit 1
    [ -d "$taken" ] || exit 1
    case "$2" in -f) ;; *) [ "$(cat "$taken/state" 2>/dev/null)" != running ] || exit 2 ;; esac
    rm -r "$taken" ;;
esac
'''


class Name(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.fake = Path(temporary.name)
        (self.fake / "bin").mkdir()
        podman = self.fake / "bin/podman"
        podman.write_text(PODMAN)
        podman.chmod(podman.stat().st_mode | stat.S_IXUSR)
        self.home = self.fake / "home"
        self.data = self.home / ".local/share/fixture"
        self.data.mkdir(parents=True)
        (self.data / "document").write_text("kept")
        self.reported = mock.Mock()
        for patcher in (mock.patch.dict(os.environ, {"PATH": f"{self.fake}/bin:/usr/bin:/bin", "FAKE": str(self.fake),
                                                     "XDG_RUNTIME_DIR": str(self.fake)}, clear=True),
                        mock.patch("pathlib.Path.home", return_value=self.home),
                        mock.patch("luma_installer.closure_launcher.enter_scope"),
                        mock.patch.object(launcher, "_private_home", return_value=self.data),
                        mock.patch.object(launcher, "_start_bus_proxy", return_value=(None, None)),
                        mock.patch.object(launcher, "_start_display", return_value=None),
                        mock.patch.object(launcher, "_person_folders", return_value=[]),
                        mock.patch.object(launcher.launch_guard, "should_capture", return_value=True),
                        mock.patch.object(launcher.launch_guard, "report", self.reported)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def lines(self, name: str) -> list[str]:
        try:
            return (self.fake / name).read_text().splitlines()
        except FileNotFoundError:
            return []

    def calls(self) -> list[str]:
        return [" ".join(line.split()[:2]) for line in self.lines("calls")]

    def leftover(self, state: str = "") -> None:
        (self.fake / NAME).mkdir()
        if state:
            (self.fake / NAME / "state").write_text(state)

    def together(self, count: int = 2) -> list[int]:
        results: list[int] = []
        clicks = [threading.Thread(target=lambda: results.append(launcher._launch_deb(dict(RECORD))))
                  for _ in range(count)]
        for click in clicks:
            click.start()
        for click in clicks:
            click.join(30)
        return results

    def test_an_ordinary_start_runs_nothing_extra(self):
        self.assertEqual(launcher._launch_deb(dict(RECORD)), 0)
        self.assertEqual(self.calls(), ["container inspect", "run --rm"])

    def test_a_leftover_only_the_storage_knows_is_cleared(self):
        self.leftover()
        self.assertEqual(launcher._launch_deb(dict(RECORD)), 0)
        self.assertEqual(self.lines("started"), ["started"])
        self.assertEqual((self.data / "document").read_text(), "kept")
        self.reported.assert_not_called()

    def test_a_stopped_or_half_removed_leftover_is_cleared(self):
        for count, state in enumerate(("exited", "removing"), 1):
            with self.subTest(state=state):
                self.leftover(state)
                self.assertEqual(launcher._launch_deb(dict(RECORD)), 0)
                self.assertEqual(self.lines("started"), ["started"] * count)

    def test_a_leftover_is_cleared_when_a_terminal_has_the_error_output(self):
        self.leftover()
        with mock.patch.object(launcher.launch_guard, "should_capture", return_value=False):
            self.assertEqual(launcher._launch_deb(dict(RECORD)), 0)
        self.assertEqual(self.lines("started"), ["started"])

    def test_two_clicks_open_one_application(self):
        with mock.patch.dict(os.environ, {"FAKE_LIFE": "2"}):
            self.assertEqual(self.together(), [0, 0])
        self.assertEqual((self.lines("started"), self.lines("joined")), (["started"], ["joined"]))
        self.assertFalse([call for call in self.calls() if call.startswith("rm")])
        self.reported.assert_not_called()

    def test_clicks_on_a_leftover_open_one_application(self):
        self.leftover()
        with mock.patch.dict(os.environ, {"FAKE_LIFE": "2"}):
            self.assertEqual(self.together(3), [0, 0, 0])
        self.assertEqual((self.lines("started"), self.lines("joined")), (["started"], ["joined"] * 2))
        self.reported.assert_not_called()

    def test_a_capsule_that_outlived_its_launcher_is_joined(self):
        # It comes up between the look and the start, with nobody holding the claim.
        self.leftover("running")
        with mock.patch.object(launcher, "_running_capsule", side_effect=[False, True]):
            self.assertEqual(launcher._launch_deb(dict(RECORD)), 0)
        self.assertEqual(self.calls(), ["run --rm", "exec " + NAME])
        self.assertTrue((self.fake / NAME).is_dir())

    def test_a_running_capsule_is_never_removed(self):
        self.leftover("running")
        self.assertFalse(capsule_name.clear_leftover(NAME))
        self.assertTrue((self.fake / NAME).is_dir())

    def test_without_the_claim_nothing_is_removed(self):
        self.leftover()
        other = capsule_name.claim(self.fake, NAME, lambda: False)
        self.addCleanup(other.close)
        with mock.patch.object(launcher.capsule_name, "claim", return_value=None):
            self.assertEqual(launcher._launch_deb(dict(RECORD)), 125)
        self.assertFalse([call for call in self.calls() if call.startswith("rm")])
        self.reported.assert_called_once()

    def test_a_cleanup_that_fails_is_reported_as_before(self):
        self.leftover()
        with mock.patch.dict(os.environ, {"FAKE_STUCK": "1"}), \
                mock.patch.object(launcher.runtime_policy, "is_luma_flag", side_effect=lambda a: a == "--init"), \
                mock.patch.object(launcher.runtime_policy, "record_flag_backoff") as blamed:
            self.assertEqual(launcher._launch_deb(dict(RECORD)), 125)
        self.assertEqual(self.calls().count("run --rm"), 1)
        self.assertIn("already in use", self.reported.call_args.args[3].stderr[-1])
        blamed.assert_not_called()

    def test_a_claim_waits_its_turn_and_gives_up(self):
        first = capsule_name.claim(self.fake, NAME, lambda: False)
        started = time.monotonic()
        self.assertIsNone(capsule_name.claim(self.fake, NAME, lambda: False, wait=0.3))
        self.assertGreaterEqual(time.monotonic() - started, 0.3)
        self.assertIsNone(capsule_name.claim(self.fake, NAME, lambda: True))
        first.close()
        second = capsule_name.claim(self.fake, NAME, lambda: False, wait=0)
        self.assertIsNotNone(second)
        self.assertFalse(os.get_inheritable(second.fileno()))
        second.close()


if __name__ == "__main__":
    unittest.main()
