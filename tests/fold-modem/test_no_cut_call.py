#!/usr/bin/python3
"""The mode switch and the card reload never take the modem away under a call. Every command is a stand-in in this
process or in a folder of its own: no modem, no bus, no call."""
import importlib.machinery, os, pathlib, subprocess, sys, tempfile, types, unittest

try:
    import gi  # noqa: F401
except ImportError:                      # only the D-Bus face needs it
    sys.modules["gi"] = types.SimpleNamespace(require_version=lambda *a: None)
    sys.modules["gi.repository"] = types.SimpleNamespace(Gio=None, GLib=None)
HERE = pathlib.Path(__file__).resolve().parents[2] / "config/mobile/comet-initramfs/luma-fold/modem"
mode = importlib.machinery.SourceFileLoader("mode", str(HERE / "luma-fold-mobile-mode.py")).load_module()
LINE = "    /org/freedesktop/ModemManager1/Call/3 outgoing (%s)\n"


class Modem(mode.Modem):
    """Lists a call for the first `looks` looks and notes the order of everything else."""
    def __init__(self, paths, looks):
        super().__init__(paths)
        self.looks, self.order = looks, []

    def run(self, *args, timeout=60):
        if "--voice-list-calls" in args:
            self.looks -= 1
            return 0, LINE % "terminated" + (LINE % "active" if self.looks >= 0 else "")
        self.order.append(" ".join(args[1:4]))
        return (1, "") if "restart" in args else (0, "")

    def sleep(self, seconds):
        self.order.append("wait")


class NoCutCall(unittest.TestCase):
    def switch(self, looks):
        root = tempfile.mkdtemp()
        paths = mode.Paths(root)
        os.makedirs(f"{paths.prepared}/data", exist_ok=True)
        for p in (paths.nm_connection, paths.nm_conf):
            os.makedirs(os.path.dirname(p), exist_ok=True)
        modem = Modem(paths, looks)
        mode.Switcher(paths, modem).apply("calls", "data", window=True)   # as for a picture message
        return modem.order

    def test_the_switch_waits(self):
        order = self.switch(3)
        self.assertEqual(order[:3], ["wait", "wait", "-m any --disable"])

    def test_no_call_no_wait(self):
        self.assertEqual(self.switch(0)[0], "-m any --disable")

    def test_the_card_reload_waits(self):
        work = pathlib.Path(tempfile.mkdtemp())
        log = work / "log"
        (work / "mmcli").write_text(f'#!/bin/sh\nn=$(cat {work}/n 2>/dev/null || echo 0); echo $((n+1)) > {work}/n\n'
                                    f'[ $n -lt 2 ] && echo "{(LINE % "dialing").strip()}"\necho "{(LINE % "terminated").strip()}"\n')
        for name in ("systemctl", "python3", "sleep"):
            (work / name).write_text(f'#!/bin/sh\necho {name} "$1" "$2" >> {log}\n')
        (work / "timeout").write_text('#!/bin/sh\nwhile [ "$1" = -s ] || [ "$1" = KILL ] || [ "$1" -gt 0 ] 2>/dev/null; do shift; done\nexec "$@"\n')
        for p in work.glob("*"):
            p.chmod(0o755)
        subprocess.run(["sh", str(HERE / "luma-fold-esim-switch.sh")], env={"PATH": f"{work}:/usr/bin:/bin"}, check=True, stdout=subprocess.DEVNULL)
        self.assertEqual([x.strip() for x in log.read_text().splitlines()[:3]], ["sleep 5", "sleep 5", "systemctl stop ModemManager.service"])


    def test_no_answer_is_a_call_for_two_minutes(self):
        class Silent(mode.Modem):
            def run(self, *args, timeout=60):
                return 1, ""
        modem, now = Silent(mode.Paths(tempfile.mkdtemp())), [0]
        clock, mode.time.monotonic = mode.time.monotonic, lambda: now[0]
        try:
            self.assertTrue(modem.calling())
            now[0] = 119
            self.assertTrue(modem.calling())
            now[0] = 121
            self.assertFalse(modem.calling())
        finally:
            mode.time.monotonic = clock

    def test_the_shared_guard_answers_first(self):
        guard = pathlib.Path(tempfile.mkdtemp()) / "guard"
        old, mode.CALL_GUARD = mode.CALL_GUARD, str(guard)
        try:
            for code in (0, 1):
                guard.write_text(f'#!/bin/sh\n[ "$1" = busy ] || exit 2\nexit {code}\n')
                guard.chmod(0o755)
                self.assertEqual(mode.Modem(mode.Paths(tempfile.mkdtemp())).calling(), code == 0)
        finally:
            mode.CALL_GUARD = old


if __name__ == "__main__":
    unittest.main()
