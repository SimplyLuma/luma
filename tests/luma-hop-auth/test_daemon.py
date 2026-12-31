# SPDX-License-Identifier: Apache-2.0
import json
import os
import pwd
import socket
import subprocess
import tempfile
import unittest
import unittest.mock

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

    def verify(self, d, password, device="mac", connection="c1", pid=None, **extra):
        header, secret = daemon.parse_request(request("verify", password.encode(), device=device, name="Mac",
                                                      connection=connection, route="local", **extra))
        return dict(line.split("=", 1) for line in d.handle(header, secret, pid).decode().splitlines())

    def tearDown(self):
        if hasattr(self, "tmp"):
            self.tmp.cleanup()

    def test_locked_target_unlocks_and_relocks(self):
        d = self.make("locked")
        self.assertEqual(self.verify(d, CANARY), {"result": "ok", "action": "unlocked", "presence": "unattended",
                                                 "approval": "none"})
        self.assertEqual(self.target.calls, ["unlock"])
        last = json.load(open(os.path.join(self.tmp.name, "run", "last-sign-in")))
        self.assertEqual((last["name"], last["action"]), ("Mac", "unlocked"))
        header, secret = daemon.parse_request(request("end", connection="c1"))
        self.assertIn(b"locked=1", d.handle(header, secret))
        self.assertEqual(self.target.calls, ["unlock", "lock"])

    def test_nothing_opens_for_a_host_that_hung_up(self):
        for state in ("locked", "signed-out"):
            d = self.make(state)
            header, secret = daemon.parse_request(request("verify", CANARY.encode(), device="mac", name="Mac",
                                                          connection="c1", route="local", peer="member"))
            self.assertIn(b"result=error", d.handle(header, secret, None, lambda: False))
            self.assertEqual((self.target.calls, d.connections), ([], {}), state)

    def test_a_host_that_hangs_up_during_the_unlock_relocks(self):
        """Over the real socket: the record is there before the unlock, and an answer nobody takes is an end."""
        d = self.make("locked")
        d.allowed_uids = lambda: {os.getuid()}
        host, conn = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        unlock = self.target.unlock

        def slow(uid):
            self.assertIn("c1", d.connections)
            self.assertTrue(os.path.exists(os.path.join(d.run_dir, "active")))
            host.close()
            return unlock(uid)
        self.target.unlock = slow
        host.sendall(request("verify", CANARY.encode(), device="mac", name="Mac", connection="c1", route="local"))
        d.serve_client(conn)
        self.assertEqual((self.target.calls, d.connections), (["unlock", "lock"], {}))

    def test_a_waiting_host_is_not_taken_for_gone(self):
        d = self.make("locked")
        d.allowed_uids = lambda: {os.getuid()}
        host, conn = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        host.sendall(request("verify", CANARY.encode(), device="mac", name="Mac", connection="c1", route="local"))
        d.serve_client(conn)
        self.assertIn(b"result=ok\naction=unlocked", host.recv(4096))
        self.assertEqual(self.target.calls, ["unlock"])
        host.close()

    def test_an_unlock_that_fails_is_locked_again(self):
        d = self.make("locked")
        self.target.unlock = lambda uid: self.target.calls.append("unlock") or False
        self.assertEqual(self.verify(d, CANARY)["result"], "error")
        self.assertEqual((self.target.calls, d.connections), (["unlock", "lock"], {}))

    def test_session_that_will_not_lock_is_ended(self):
        d = self.make("locked")
        self.verify(d, CANARY)
        self.target.lock_result = "signed-out"
        header, secret = daemon.parse_request(request("end", connection="c1"))
        self.assertIn(b"locked=1", d.handle(header, secret))
        with open(os.path.join(self.tmp.name, "log", "audit.jsonl")) as log:
            audit = [json.loads(line) for line in log]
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
        with open(os.path.join(self.tmp.name, "log", "audit.jsonl")) as log:
            audit = [json.loads(line) for line in log]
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

    def test_attended_target_asks_unverified_peer(self):
        # A peer the host only knows from its hand-written list (no peer= or peer=listed) still needs approval
        # (A-1), and A-3 caps the prompts.
        d = self.make("attended")
        reply = self.verify(d, CANARY)
        self.assertEqual((reply["presence"], reply["approval"]), ("attended", "ask"))
        for i in range(2):
            self.assertEqual(self.verify(d, CANARY, connection=f"l{i}", peer="listed")["approval"], "ask")
        self.assertEqual(self.verify(d, CANARY, connection="l9", peer="listed")["result"], "approval-limit")

    def test_own_device_comes_in_unattended(self):
        # A-1 (owner decision 2026-11-30): an account member on the right password is never asked about,
        # someone at the target or not, and no approval prompt is counted against A-3.
        d = self.make("attended")
        for i in range(5):
            reply = self.verify(d, CANARY, connection=f"m{i}", peer="member")
            self.assertEqual(reply, {"result": "ok", "action": "none", "presence": "attended", "approval": "none"})
        self.assertEqual(d.state.devices["mac"].approvals if "mac" in d.state.devices else [], [])
        with open(os.path.join(self.tmp.name, "log", "audit.jsonl")) as log:
            audit = [json.loads(line) for line in log]
        self.assertEqual(audit[-1]["detail"], "peer=member approval=none")

    def test_own_device_unlocks_and_signs_in_without_approval(self):
        for state, action in (("locked", "unlocked"), ("signed-out", "signed-in"), ("active", "none")):
            d = self.make(state)
            reply = self.verify(d, CANARY, peer="member")
            self.assertEqual((reply["result"], reply["action"], reply["approval"]), ("ok", action, "none"), state)
            header, secret = daemon.parse_request(request("end", connection="c1"))
            d.handle(header, secret)
            if action != "none":
                self.assertEqual(self.target.calls[-1], "lock", state)
            self.tmp.cleanup()

    def test_own_device_lockout_unchanged(self):
        d = self.make("attended")
        results = [self.verify(d, "nope", connection=f"c{i}", peer="member")["result"] for i in range(6)]
        self.assertEqual(results, ["wrong"] * 4 + ["locked-out", "locked-out"])
        self.assertEqual(self.verify(d, CANARY, connection="c9", peer="member")["result"], "locked-out")

    def test_ask_own_devices_setting(self):
        d = self.make("attended")
        d.set_ask_own_devices(True)
        self.assertEqual(self.verify(d, CANARY, peer="member")["approval"], "ask")
        with open(os.path.join(self.tmp.name, "state", "config.json")) as config:
            stored = json.load(config)
        self.assertTrue(stored["ask_own_devices"])
        # Turning Hop on again keeps the choice.
        fake = pwd.struct_passwd(("hopper", "x", 1000, 1000, "", "/home/hopper", "/bin/sh"))
        with unittest.mock.patch.object(daemon.pwd, "getpwuid", return_value=fake):
            d.set_enabled(True, 1000)
        self.assertTrue(d.config["ask_own_devices"])
        d.set_ask_own_devices(False)
        self.assertEqual(self.verify(d, CANARY, connection="c2", peer="member")["approval"], "none")

    def test_bad_peer_refused(self):
        d = self.make("attended")
        self.assertEqual(self.verify(d, CANARY, peer="stranger")["result"], "error")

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

    # -- op=check, luma-borrowd's question ------------------------------
    def ask(self, d, password, op="check", device="mac", borrow=True, **extra):
        """Over the real socket: who may ask is decided by the caller's group."""
        d.check_gids = lambda: {os.getgid()} if borrow else set()
        d.allowed_uids = lambda: {os.getuid()}
        caller, conn = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        caller.sendall(request(op, password.encode(), device=device, name="Mac", **extra))
        d.serve_client(conn)
        reply = caller.recv(4096).decode()
        caller.close()
        return dict(line.split("=", 1) for line in reply.splitlines())

    def as_person(self, uid=1000):
        """The tests may run as root in a build root: every uid is a person's account with this name."""
        entry = pwd.getpwuid(os.getuid())
        patch = unittest.mock.patch.object(daemon.pwd, "getpwuid", lambda _uid: entry)
        patch.start()
        self.addCleanup(patch.stop)
        return uid

    def test_check_says_yes_or_no_and_opens_nothing(self):
        uid = self.as_person()
        for state in ("locked", "signed-out", "attended"):
            d = self.make(state)
            header, secret = daemon.parse_request(request("check", CANARY.encode(), device="mac", name="Mac"))
            self.assertEqual(d.check(header, secret, uid), b"result=ok\n")
            self.assertEqual((self.target.calls, d.connections), ([], {}), state)
            self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "run", "last-sign-in")))
            header, secret = daemon.parse_request(request("check", b"nope", device="mac", name="Mac"))
            self.assertTrue(d.check(header, secret, uid).startswith(b"result=wrong\n"))

    def test_check_works_while_hop_is_off_and_counts_on_when_it_goes_on(self):
        uid = self.as_person()
        d = self.make()
        d.config, d.owner = {"enabled": False}, lambda: None
        for expected in ("wrong",) * 4 + ("locked-out",):
            header, secret = daemon.parse_request(request("check", b"nope", device="mac"))
            self.assertIn(f"result={expected}\n".encode(), d.check(header, secret, uid))
        d.set_enabled(True, uid)
        me = pwd.getpwuid(uid)
        d.owner = lambda: (me.pw_name, uid)
        self.assertEqual(self.verify(d, CANARY)["result"], "locked-out")

    def test_check_and_hop_share_one_lockout(self):
        uid = self.as_person()
        d = self.make()
        d.config["owner_uid"] = uid
        for i in range(3):
            self.verify(d, "nope", connection=f"c{i}")
        header, secret = daemon.parse_request(request("check", b"nope", device="mac"))
        self.assertIn(b"result=wrong", d.check(header, secret, uid))
        self.assertEqual(self.verify(d, "nope", connection="c8")["result"], "locked-out")
        header, secret = daemon.parse_request(request("check", CANARY.encode(), device="mac"))
        self.assertIn(b"result=locked-out", d.check(header, secret, uid))

    def test_another_account_cannot_pause_hop(self):
        self.as_person()
        d = self.make()
        d.config["owner_uid"] = 1000
        for i in range(25):
            header, secret = daemon.parse_request(request("check", b"nope", device=f"d{i}"))
            last = d.check(header, secret, 1001)
        self.assertIn(b"result=paused", last)
        self.assertEqual(self.verify(d, CANARY)["result"], "ok")
        header, secret = daemon.parse_request(request("check", CANARY.encode(), device="new"))
        self.assertIn(b"result=paused", d.check(header, secret, 1001))
        d.resume(1001)
        header, secret = daemon.parse_request(request("check", CANARY.encode(), device="new"))
        self.assertIn(b"result=ok", d.check(header, secret, 1001))

    def test_a_pause_without_hop_ends_after_a_day(self):
        uid = self.as_person()
        for enabled, expected in ((False, b"result=ok"), (True, b"result=paused")):
            d = self.make()
            d.config = {"enabled": enabled, "owner_uid": uid}
            for i in range(20):
                header, secret = daemon.parse_request(request("check", b"nope", device=f"d{i}"))
                d.check(header, secret, uid)
            header, secret = daemon.parse_request(request("check", CANARY.encode(), device="new"))
            self.assertIn(b"result=paused", d.check(header, secret, uid))
            d.state.paused_at -= 86400
            self.assertIn(expected, d.check(header, secret, uid))

    def test_no_account_fills_the_disk_with_notes(self):
        uid = self.as_person()
        d = self.make()
        header, secret = daemon.parse_request(request("check", CANARY.encode(), device="mac"))
        for _ in range(200):
            self.assertIn(b"result=ok", d.check(header, secret, uid))
        lines = d.audit.recent(500)
        self.assertEqual(len(lines), daemon.NOTES)
        self.assertEqual((lines[0]["event"], lines[0]["detail"]), ("check-ok", f"uid {uid}"))
        # Another account's are written all the same.
        d.check(header, secret, uid + 1)
        self.assertEqual(d.audit.recent(500)[-1]["detail"], f"uid {uid + 1}")

    def test_check_refuses_accounts_that_are_no_persons(self):
        d = self.make()
        for uid in (0, 999, 65534, 4_000_000_000):
            header, secret = daemon.parse_request(request("check", CANARY.encode(), device="mac"))
            self.assertIn(b"result=error", d.check(header, secret, uid))

    def test_only_luma_borrowd_may_check_and_it_may_nothing_else(self):
        d = self.make("locked")
        d.check = lambda header, secret, uid: b"result=ok\nasked=1\n"
        self.assertEqual(self.ask(d, CANARY)["asked"], "1")
        # Hop's own callers, the owner's programs among them, can't ask it.
        self.assertEqual(self.ask(d, CANARY, borrow=False), {"result": "error", "detail": "unknown op"})
        for op in ("verify", "state", "end", "audit"):
            self.assertEqual(self.ask(d, CANARY, op=op, connection="c1", route="local")["result"], "error", op)
        self.assertEqual((self.target.calls, d.connections), ([], {}))

    def test_each_installed_program_may_check(self):
        found = {"luma-borrow": 901, "luma-device-files": 902}
        def group(name):
            return unittest.mock.Mock(gr_gid=found[name])
        with unittest.mock.patch.object(daemon.grp, "getgrnam", group):
            self.assertEqual(daemon.Daemon.check_gids(), {901, 902})
            del found["luma-borrow"]
            self.assertEqual(daemon.Daemon.check_gids(), {902})

    def test_a_stranger_is_not_answered(self):
        d = self.make("locked")
        d.check_gids, d.allowed_uids = lambda: set(), lambda: set()
        caller, conn = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        caller.sendall(request("check", CANARY.encode(), device="mac"))
        d.serve_client(conn)
        with self.assertRaises(ConnectionResetError):   # hung up without reading
            caller.recv(4096)
        caller.close()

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
