# SPDX-License-Identifier: Apache-2.0
import json
import os
import pwd
import subprocess
import tempfile
import unittest

from luma_hop_auth import daemon

CANARY = "canary-Pa55-hop"


class FakeTarget:
    def __init__(self, state):
        self.state, self.calls, self.lock_result = state, [], "locked"

    def target_state(self, uid):
        return self.state

    def unlock(self, uid):
        self.calls.append("unlock")
        self.state = "active"
        return True

    def lock(self, uid):
        self.calls.append("lock")
        return self.lock_result

    def gdm_sign_in(self, user, secret):
        self.calls.append(("sign-in", user, bytes(secret)))
        return None

    def wait_for_session(self, uid):
        return True

    def set_units(self, enabled, units):
        self.calls.append(("units", enabled, units))


def request(op, secret=b"", **fields):
    head = "".join(f"{k}={v}\n" for k, v in dict(op=op, **fields).items()).encode() + b"\n"
    return memoryview(bytearray(head + secret))


class DaemonTest(unittest.TestCase):
    def make(self, state="locked"):
        self.tmp = tempfile.TemporaryDirectory()
        for sub in ("state", "log", "run"):
            os.mkdir(os.path.join(self.tmp.name, sub))
        self.target = FakeTarget(state)
        checker = lambda service, user, secret: service == "luma-hop" and bytes(secret) == CANARY.encode()
        d = daemon.Daemon(*(os.path.join(self.tmp.name, s) for s in ("state", "log", "run")),
                          checker=checker, target=self.target)
        me = pwd.getpwuid(os.getuid())
        d.config = {"enabled": True, "owner": me.pw_name, "owner_uid": me.pw_uid}
        d.owner = lambda: (me.pw_name, me.pw_uid)
        return d

    def verify(self, d, password, device="mac", connection="c1", pid=None):
        header, secret = daemon.parse_request(request("verify", password.encode(), device=device, name="Mac",
                                                      connection=connection, route="local"))
        return dict(line.split("=", 1) for line in d.handle(header, secret, pid).decode().splitlines())

    def tearDown(self):
        if hasattr(self, "tmp"):
            self.tmp.cleanup()

    def test_locked_target_unlocks_and_relocks(self):
        d = self.make("locked")
        self.assertEqual(self.verify(d, CANARY), {"result": "ok", "action": "unlocked", "presence": "unattended"})
        self.assertEqual(self.target.calls, ["unlock"])
        last = json.load(open(os.path.join(self.tmp.name, "run", "last-sign-in")))
        self.assertEqual((last["name"], last["action"]), ("Mac", "unlocked"))
        header, secret = daemon.parse_request(request("end", connection="c1"))
        self.assertIn(b"locked=1", d.handle(header, secret))
        self.assertEqual(self.target.calls, ["unlock", "lock"])

    def test_session_that_will_not_lock_is_ended(self):
        d = self.make("locked")
        self.verify(d, CANARY)
        self.target.lock_result = "signed-out"
        header, secret = daemon.parse_request(request("end", connection="c1"))
        self.assertIn(b"locked=1", d.handle(header, secret))
        audit = [json.loads(line) for line in open(os.path.join(self.tmp.name, "log", "audit.jsonl"))]
        self.assertEqual(audit[-1]["result"], "signed-out")

    def test_host_exit_without_end_relocks(self):
        d = self.make("locked")
        host = subprocess.Popen(["sleep", "60"])
        self.assertEqual(self.verify(d, CANARY, pid=host.pid)["action"], "unlocked")
        host.kill()
        host.wait()
        context = daemon.GLib.MainContext.default()
        for _ in range(100):
            if "c1" not in d.connections:
                break
            context.iteration(True)
        self.assertNotIn("c1", d.connections)
        self.assertEqual(self.target.calls, ["unlock", "lock"])
        audit = [json.loads(line) for line in open(os.path.join(self.tmp.name, "log", "audit.jsonl"))]
        self.assertEqual((audit[-1]["result"], audit[-1]["detail"]), ("locked", "by host exit"))

    def test_end_drops_the_host_watch(self):
        d = self.make("locked")
        host = subprocess.Popen(["sleep", "60"])
        self.verify(d, CANARY, pid=host.pid)
        header, secret = daemon.parse_request(request("end", connection="c1"))
        self.assertIn(b"locked=1", d.handle(header, secret))
        host.kill()
        host.wait()
        while daemon.GLib.MainContext.default().iteration(False):
            pass
        self.assertEqual(self.target.calls, ["unlock", "lock"])

    def test_auth_restart_relocks(self):
        d = self.make("locked")
        self.verify(d, CANARY)
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "run", "active")))
        fresh = daemon.Daemon(*(os.path.join(self.tmp.name, s) for s in ("state", "log", "run")), target=self.target)
        fresh.config, fresh.owner = d.config, d.owner
        fresh.relock_after_restart()
        self.assertEqual(self.target.calls, ["unlock", "lock"])
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "run", "active")))

    def test_signed_out_target_signs_in_through_gdm(self):
        d = self.make("signed-out")
        self.assertEqual(self.verify(d, CANARY)["action"], "signed-in")
        self.assertEqual(self.target.calls[0][2], CANARY.encode())

    def test_attended_target_needs_approval(self):
        d = self.make("attended")
        self.assertEqual(self.verify(d, CANARY)["presence"], "attended")

    def test_wrong_password_never_logged_and_locks_out(self):
        d = self.make("locked")
        results = [self.verify(d, "wrong-" + CANARY, connection=f"c{i}")["result"] for i in range(6)]
        self.assertEqual(results, ["wrong"] * 4 + ["locked-out", "locked-out"])
        # A right password during the lockout is not even checked.
        self.assertEqual(self.verify(d, CANARY, connection="c9")["result"], "locked-out")
        self.assertEqual(self.target.calls, [])
        for root, _dirs, files in os.walk(self.tmp.name):
            for name in files:
                self.assertNotIn(CANARY, open(os.path.join(root, name)).read())

    def test_lockout_survives_restart(self):
        d = self.make("locked")
        for i in range(5):
            self.verify(d, "nope", connection=f"c{i}")
        again = daemon.Daemon(*(os.path.join(self.tmp.name, s) for s in ("state", "log", "run")),
                              checker=lambda *a: True, target=self.target)
        again.owner = d.owner
        self.assertEqual(self.verify(again, CANARY, connection="cx")["result"], "locked-out")

    def test_off_and_bad_requests(self):
        d = self.make("locked")
        d.owner = lambda: None
        self.assertEqual(self.verify(d, CANARY)["result"], "off")
        d = self.make("locked")
        header, secret = daemon.parse_request(request("verify", b"x", device="../etc", connection="c",
                                                      route="local"))
        self.assertIn(b"result=error", d.handle(header, secret))
        with self.assertRaises(ValueError):
            daemon.parse_request(memoryview(bytearray(b"op=verify\nop=state\n\n")))
        with self.assertRaises(ValueError):
            daemon.parse_request(memoryview(bytearray(b"op=verify" + b"x" * 2000)))

    def test_host_audit_whitelist(self):
        d = self.make()
        header, _ = daemon.parse_request(request("audit", event="tunnel-refused", device="x1", result="bad key"))
        self.assertIn(b"result=ok", d.handle(header, memoryview(b"")))
        header, _ = daemon.parse_request(request("audit", event="auth-ok", device="x1"))
        self.assertIn(b"result=error", d.handle(header, memoryview(b"")))

    def test_device_names_are_cleaned(self):
        self.assertEqual(daemon.clean_name("Mac\x1b[31m\nEvil"), "Mac[31mEvil")
        self.assertEqual(daemon.clean_name(""), "Unknown device")


if __name__ == "__main__":
    unittest.main()
