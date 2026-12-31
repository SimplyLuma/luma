#!/usr/bin/python3
"""The Pixel 9's IMS watchdog never restarts ModemManager under a call. Every command is a stand-in in a folder of its
own: no modem, no bus, no call."""
import pathlib
import subprocess
import tempfile
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parents[2] / "scripts/mobile/pixel9-tokay/system/luma-tokay-ims-watchdog.sh"


class Watchdog(unittest.TestCase):
    def run_once(self, calls, guard=None):
        """One round with everything else asking for a restart; what was restarted."""
        d = pathlib.Path(tempfile.mkdtemp())
        tool = {
            "sleep": f'[ "$1" = 60 ] || exit 0\nn=$(cat {d}/n 2>/dev/null || echo 0); echo $((n+1)) > {d}/n; [ $n -lt 1 ]',
            "systemctl": f'case "$*" in *Monotonic*) echo 1000000;; *MainPID*) echo 7;; *) echo "$*" >> {d}/log;; esac',
            "cut": "echo 1000", "busctl": "exit 1", "journalctl": 'printf "SETUP_DATA_CALL (IMS\\nSETUP_DATA_CALL (IMS\\n"',
            "timeout": 'shift; exec "$@"', "seq": "echo 1",
            "mmcli": f'case "$*" in *voice*) {calls};; -L) echo Modem;; *) echo "state: registered";; esac'}
        for name, body in tool.items():
            (d / name).write_text("#!/bin/sh\n" + body + "\n")
            (d / name).chmod(0o755)
        if guard is not None:
            (d / "guard").write_text(f'#!/bin/sh\n[ "$1" = busy ] || exit 2\nexit {guard}\n')
            (d / "guard").chmod(0o755)
        subprocess.run(["sh", str(SCRIPT)], env={"PATH": f"{d}:/usr/bin:/bin", "LUMA_CALL_GUARD": str(d / "guard")},
                       stdout=subprocess.DEVNULL, timeout=20)
        log = d / "log"
        return log.read_text().splitlines() if log.exists() else []

    def test_restarts_without_a_call(self):
        self.assertEqual(self.run_once("echo none")[0], "restart ModemManager.service")
        self.assertTrue(self.run_once("echo /Call/1", guard=1))         # the guard has the word where it is there

    def test_never_under_a_call_or_without_an_answer(self):
        self.assertEqual(self.run_once("echo '/org/freedesktop/ModemManager1/Call/1 outgoing (dialing)'"), [])
        self.assertEqual(self.run_once("exit 1"), [])
        self.assertEqual(self.run_once("echo none", guard=0), [])


if __name__ == "__main__":
    unittest.main()
