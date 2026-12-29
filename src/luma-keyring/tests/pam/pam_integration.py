#!/usr/bin/python3 -sP
# SPDX-License-Identifier: MPL-2.0
"""pam_luma_keyring.so in a real passwd stack, against real /etc/shadow.

Destructive to nothing but a throwaway account it creates (and removes):
run as root on a disposable Fedora system or VM with systemd running
(systemd-creds and systemd-userdbd), never on someone's own machine:

    meson setup build && ninja -C build
    sudo python3 tests/pam/pam_integration.py build

Every case drives pam_chauthtok as set-user-ID passwd does (tests/pam/
chauthtok.c) through a copy of Fedora's passwd stack with the module added,
and, where a change fails, compares the prompts with the same stack without
the module. The sign-in cases drive pam_open_session as gdm does after a
password sign-in (tests/pam/open_session.c), with a stand-in helper that
records how it was run.
"""

import json
import os
import pwd
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
SOURCE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SOURCE))

from luma_keyring import autounlock  # noqa: E402

BUILD = Path(sys.argv.pop(1) if len(sys.argv) > 1 else SOURCE / "build").resolve()
USER = "luma-keyring-pamtest"
OLD = "Old-Pass-for-tests-7431"
NEW = "New-Pass-for-tests-9182"
NEWER = "Newer-Pass-for-tests-2654"
NEWEST = "Newest-Pass-for-tests-5807"
PAM_D = Path("/etc/pam.d")
NO_SUBIDS = ("-K", "SUB_UID_COUNT=0", "-K", "SUB_GID_COUNT=0")
SERVICES = ("luma-kt-passwd", "luma-kt-passwd-plain", "luma-kt-passwd-fail",
            "luma-kt-passwd-fail-plain", "luma-kt-auth-fail", "luma-kt-session",
            "luma-kt-unlock", "luma-kt-unlock-unix")


def run(*args, **kwargs):
    return subprocess.run(args, check=True, capture_output=True, text=True, **kwargs)


class PamTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.geteuid() != 0:
            raise unittest.SkipTest("needs root on a disposable system")
        cls.work = Path(tempfile.mkdtemp(prefix="luma-kt-"))
        os.chmod(cls.work, 0o755)
        cls.gdm_conf = cls.work / "custom.conf"
        cls.gdm_conf.write_text("")
        cls.module = BUILD / "pam_luma_keyring.so"
        cls.driver = BUILD / "chauthtok"
        # The real helper, with the source tree on its path and the recovery
        # script where the package would install it.
        cls.helper = cls.work / "luma-keyring"
        cls.helper.write_text(
            "#!/bin/sh\n"
            "exec /usr/bin/python3 -BsP -c '\n"
            "import sys; from pathlib import Path\n"
            f"sys.path.insert(0, \"{SOURCE}\")\n"
            "from luma_keyring import autounlock, cli\n"
            f"autounlock.RECOVERY_TOOL = Path(\"{SOURCE}/tools/luma-keyring-recover-standalone\")\n"
            "raise SystemExit(cli.dispatch(sys.argv))' luma-keyring \"$@\"\n")
        cls.helper.chmod(0o755)
        # Stands in for the helper at sign-in: records its arguments, its
        # environment and how long the password was (never the password).
        cls.record = cls.work / "sign-in.json"
        cls.stub = cls.work / "luma-keyring-stub"
        cls.stub.write_text(
            "#!/usr/bin/python3 -IB\n"
            "import json, os, sys\n"
            f"with open({str(cls.record)!r}, 'w') as out:\n"
            "    json.dump({'argv': sys.argv[1:], 'env': dict(os.environ),\n"
            "               'length': len(sys.stdin.read()), 'uid': os.getuid()}, out)\n")
        cls.stub.chmod(0o755)
        cls.runtime = cls.work / "run-user"
        cls.runtime.mkdir()
        cls.reached = cls.work / "reached"
        cls.reached_by = cls.work / "pam-gnome-keyring-stub"
        cls.reached_by.write_text(f"#!/bin/sh\ntouch {cls.reached}\n")
        cls.reached_by.chmod(0o755)
        line = f"-password   optional\t{cls.module} helper={cls.helper} debug\n"
        stacks = {
            # Fedora's /etc/pam.d/passwd, with and without the module.
            "luma-kt-passwd": f"password substack system-auth\n{line}password substack postlogin\n",
            "luma-kt-passwd-plain": "password substack system-auth\npassword substack postlogin\n",
            # pam_pwquality sets the new token, then the change fails in the
            # update phase (as pam_unix failing to write would).
            "luma-kt-auth-fail": ("password requisite pam_pwquality.so\n"
                                  "password requisite pam_exec.so quiet /usr/bin/false\n"
                                  "password sufficient pam_unix.so yescrypt shadow use_authtok\n"
                                  "password required pam_deny.so\n"),
            "luma-kt-passwd-fail": f"password substack luma-kt-auth-fail\n{line}",
            "luma-kt-passwd-fail-plain": "password substack luma-kt-auth-fail\n",
            # gdm-password's session phase, after pam_gnome_keyring.
            # pam_unix sets PAM_AUTHTOK from the prompt whether or not it is
            # right, and is optional here, so the module's own check is tested.
            # gdm-password's auth phase around pam_gnome_keyring's line, which
            # pam_exec stands in for: it records that it was reached.
            "luma-kt-unlock-unix": ("auth sufficient pam_unix.so\nauth required pam_deny.so\n"),
            "luma-kt-unlock": (
                "auth substack luma-kt-unlock-unix\n"
                f"-auth [success=1 default=ignore] {cls.module} before_keyring runtime_root={cls.runtime} debug\n"
                f"auth optional pam_exec.so quiet {cls.reached_by}\n"
                f"-auth optional {cls.module} autologin_config={cls.gdm_conf} runtime_root={cls.runtime} debug\n"),
            "luma-kt-session": ("auth optional pam_unix.so\nauth required pam_permit.so\n"
                                f"-auth optional {cls.module} autologin_config={cls.gdm_conf} debug\n"
                                "session required pam_permit.so\n"
                                f"-session optional {cls.module} helper={cls.stub} "
                                f"autologin_config={cls.gdm_conf} debug\n"),
        }
        for name, text in stacks.items():
            (PAM_D / name).write_text("#%PAM-1.0\n" + text)
        subprocess.run(["userdel", "-r", USER], capture_output=True)
        run("useradd", "-m", *NO_SUBIDS, USER)
        run("chpasswd", input=f"{USER}:{OLD}\n")
        cls.account = pwd.getpwnam(USER)
        cls.home = Path(cls.account.pw_dir)
        run(str(cls.helper), "--enrol", USER, input=OLD)

    @classmethod
    def tearDownClass(cls):
        for name in SERVICES:
            (PAM_D / name).unlink(missing_ok=True)
        subprocess.run(["userdel", "-r", USER], capture_output=True)
        shutil.rmtree(cls.work, ignore_errors=True)

    # -- helpers ---------------------------------------------------------------
    @property
    def state(self):
        return autounlock.state_dir(self.home)

    def chauthtok(self, service, answers, root=False):
        args = [str(self.driver), service, USER] + (["root"] if root else [])
        started = time.monotonic()
        done = subprocess.run(args, input="".join(a + "\n" for a in answers),
                              capture_output=True, text=True, timeout=60)
        prompts = [l for l in done.stdout.splitlines() if l.startswith("prompt: ")]
        return done.returncode, prompts, time.monotonic() - started

    def shadow(self):
        return autounlock.shadow_hash(USER)

    def opens(self, name, password):
        data = (self.state / name).read_bytes()
        try:
            return autounlock.unwrap_key(data, password)
        except autounlock.WrongPassword:
            return None

    def as_user(self, code):
        """Python as the account in a clean environment, as the session runs it."""
        done = subprocess.run(
            ["setpriv", f"--reuid={self.account.pw_uid}", f"--regid={self.account.pw_gid}",
             "--clear-groups", "env", "-i", f"HOME={self.home}", "PATH=/usr/bin",
             "/usr/bin/python3", "-BsP", "-c",
             f"import sys; sys.path.insert(0, {str(SOURCE)!r})\n"
             "from luma_keyring import autounlock\n"
             "autounlock.password_changed = lambda user=None: None\n" + code],
            capture_output=True, text=True, timeout=60, cwd="/")
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def set_password(self, password):
        run("chpasswd", input=f"{USER}:{password}\n")

    # -- cases -----------------------------------------------------------------
    def test_1_wiring(self):
        """pam_luma_keyring.so is placed after pam_gnome_keyring; pam_exec is replaced."""
        sample = self.work / "passwd"
        sample.write_text("#%PAM-1.0\npassword   substack\tsystem-auth\n"
                          "-password   optional\tpam_gnome_keyring.so use_authtok\n"
                          "-password   optional\tpam_exec.so quiet expose_authtok "
                          "/usr/libexec/luma-keyring --pam-rewrap\n"
                          "password   substack\tpostlogin\n")
        setup = SOURCE / "data" / "pam" / "luma-keyring-pam-setup"
        for _ in range(2):
            run("sh", str(setup), "add", str(sample), str(self.work / "no-gdm-password"))
        self.assert_add_is_quiet_once_done(setup, sample, self.work / "no-gdm-password")
        lines = sample.read_text().splitlines()
        self.assertNotIn("expose_authtok", sample.read_text())
        self.assertEqual(sum("pam_luma_keyring.so" in l for l in lines), 1)
        self.assertEqual(lines.index("-password   optional\tpam_luma_keyring.so"),
                         lines.index("-password   optional\tpam_gnome_keyring.so use_authtok") + 1)
        run("sh", str(setup), "remove", str(sample), str(self.work / "no-gdm-password"))
        self.assertNotIn("luma", sample.read_text())
        self.assertFalse((self.work / "no-gdm-password").exists())

    def test_2_failed_change_with_a_token_keeps_the_wrap(self):
        before = (self.state / "login.wrap").read_bytes()
        hashed = self.shadow()
        code, prompts, _ = self.chauthtok("luma-kt-passwd-fail", [OLD, NEW, NEW])
        _, plain, _ = self.chauthtok("luma-kt-passwd-fail-plain", [OLD, NEW, NEW])
        self.assertNotEqual(code, 0)
        self.assertEqual(prompts, plain)
        self.assertEqual(self.shadow(), hashed)
        self.assertEqual((self.state / "login.wrap").read_bytes(), before)
        self.assertFalse((self.state / "login.wrap.prev").exists())

    def test_3_rejected_password_clears_the_token_and_adds_no_prompt(self):
        before = (self.state / "login.wrap").read_bytes()
        weak = ["a"] * 12
        code, prompts, _ = self.chauthtok("luma-kt-passwd", [OLD] + weak)
        _, plain, _ = self.chauthtok("luma-kt-passwd-plain", [OLD] + weak)
        self.assertNotEqual(code, 0)
        self.assertEqual(prompts, plain)
        self.assertNotIn("prompt: Password: ", prompts)
        self.assertEqual((self.state / "login.wrap").read_bytes(), before)

    def test_4_change_rewraps_keeps_the_previous_and_ignores_a_fifo(self):
        fifo = self.state / "login.cred.new"
        os.mkfifo(fifo, 0o600)
        os.chown(fifo, self.account.pw_uid, self.account.pw_gid)
        try:
            code, prompts, seconds = self.chauthtok("luma-kt-passwd", [OLD, NEW, NEW])
        finally:
            fifo.unlink()
        self.assertEqual(code, 0)
        self.assertEqual(len(prompts), 3)  # current, new, again: nothing added
        self.assertLess(seconds, 15)
        key = self.opens("login.wrap", NEW)
        self.assertIsNotNone(key)
        self.assertIsNone(self.opens("login.wrap", OLD))
        self.assertEqual(self.opens("login.wrap.prev", OLD), key)
        record = json.loads((self.state / "login.wrap").read_bytes())
        self.assertEqual(record["password_id"], autounlock.password_id(key, self.shadow()))
        tool = self.state / "luma-keyring-recover"
        self.assertTrue(tool.exists())
        info = tool.stat()
        self.assertEqual((info.st_uid, stat.S_IMODE(info.st_mode)), (self.account.pw_uid, 0o700))
        self.assertTrue((self.state / ".deja-dup-ignore").exists())
        for path in self.state.iterdir():
            self.assertEqual(path.stat().st_uid, self.account.pw_uid, path)

    def test_5_session_confirms_the_change(self):
        self.assertTrue((self.state / "login.wrap.prev").exists())
        # Writing /etc/shadow for another account is no password change.
        run("useradd", *NO_SUBIDS, "luma-keyring-pamtest2")
        run("userdel", "-r", "luma-keyring-pamtest2")
        self.assertEqual(self.as_user("print(autounlock.wrap_is_stale())"), "False")
        self.assertFalse((self.state / "login.wrap.prev").exists())

    def test_6_a_rolled_back_change_puts_the_confirmed_wrap_back(self):
        new_hash = self.shadow()  # confirmed in test 5
        # Two changes, neither confirmed by a session.
        code, _, _ = self.chauthtok("luma-kt-passwd", [NEW, NEWER, NEWER])
        self.assertEqual(code, 0)
        code, _, _ = self.chauthtok("luma-kt-passwd", [NEWER, NEWEST, NEWEST])
        self.assertEqual(code, 0)
        self.assertIsNotNone(self.opens("login.wrap.prev", NEW))
        run("usermod", "-p", new_hash, USER)  # /etc as it was before both changes
        self.assertEqual(self.as_user("print(autounlock.wrap_is_stale())"), "False")
        self.assertIsNotNone(self.opens("login.wrap", NEW))
        self.assertFalse((self.state / "login.wrap.prev").exists())

    def test_7_a_change_outside_pam_is_seen(self):
        hashed = self.shadow()
        self.set_password(NEWER)  # chpasswd: not the passwd stack
        self.assertEqual(self.as_user("print(autounlock.wrap_is_stale())"), "True")
        run("usermod", "-p", hashed, USER)
        self.assertEqual(self.as_user("print(autounlock.wrap_is_stale())"), "False")

    def test_8_administrator_change(self):
        code, prompts, _ = self.chauthtok("luma-kt-passwd", [NEWER, NEWER], root=True)
        self.assertEqual(code, 0)
        self.assertEqual(len(prompts), 2)
        self.assertIsNotNone(self.opens("login.wrap", NEWER))
        self.assertIsNotNone(self.opens("login.wrap.prev", NEW))

    def test_9_the_standalone_script_reaches_every_slot(self):
        import importlib.machinery
        import importlib.util

        loader = importlib.machinery.SourceFileLoader(
            "recover", str(self.state / "luma-keyring-recover"))
        spec = importlib.util.spec_from_loader("recover", loader)
        tool = importlib.util.module_from_spec(spec)
        loader.exec_module(tool)
        tool.STATE = self.state
        key = self.opens("login.wrap", NEWER)
        found = dict(tool.from_wraps(NEW))
        self.assertEqual(found.get("login.wrap.prev"), key)
        # A seal that opens with a key the keyring refuses falls through to the wraps.
        taken = []
        name = tool.recover("login", lambda: NEWER,
                            seals=lambda: iter([("login.cred", "wrong-key")]),
                            rekey=lambda old, new: taken.append(old) or old == key)
        self.assertEqual(name, "login.wrap")
        self.assertEqual(taken, ["wrong-key", key])

    def test_9a_sign_in_wiring(self):
        """The auth and session lines follow pam_gnome_keyring's in gdm-password, once each."""
        passwd, gdm = self.work / "passwd-9a", self.work / "gdm-password"
        passwd.write_text("#%PAM-1.0\npassword   substack\tsystem-auth\n"
                          "password   substack\tpostlogin\n")
        gdm.write_text("#%PAM-1.0\n"
                       "auth        substack      password-auth\n"
                       "auth        optional      pam_gnome_keyring.so\n"
                       "session     required      pam_selinux.so open\n"
                       "session     include       password-auth\n"
                       "session     optional      pam_gnome_keyring.so auto_start\n"
                       "session     include       postlogin\n")
        setup = SOURCE / "data" / "pam" / "luma-keyring-pam-setup"
        for _ in range(2):
            run("sh", str(setup), "add", str(passwd), str(gdm))
        self.assert_add_is_quiet_once_done(setup, passwd, gdm)
        lines = gdm.read_text().splitlines()
        self.assertEqual(sum("pam_luma_keyring.so" in l for l in lines), 3)
        self.assertEqual(lines.index("-auth [success=1 default=ignore] pam_luma_keyring.so before_keyring"),
                         lines.index("auth        optional      pam_gnome_keyring.so") - 1)
        self.assertEqual(lines.index("-auth       optional      pam_luma_keyring.so"),
                         lines.index("auth        optional      pam_gnome_keyring.so") + 1)
        self.assertEqual(lines.index("-session    optional      pam_luma_keyring.so"),
                         lines.index("session     optional      pam_gnome_keyring.so auto_start") + 1)
        passwd_lines = passwd.read_text().splitlines()
        self.assertEqual(passwd_lines.index("-password   optional\tpam_luma_keyring.so"),
                         passwd_lines.index("password   substack\tpostlogin") - 1)
        # A stack that has the two lines of an earlier build gets the third.
        whole = gdm.read_text()
        gdm.write_text("".join(l + "\n" for l in lines if "before_keyring" not in l))
        run("sh", str(setup), "add", str(passwd), str(gdm))
        self.assertEqual(gdm.read_text(), whole)
        run("sh", str(setup), "remove", str(passwd), str(gdm))
        self.assertNotIn("luma", gdm.read_text() + passwd.read_text())

    def assert_add_is_quiet_once_done(self, setup, *files):
        """A stack that already has its lines is left as it is, without a word."""
        before = [(f.stat().st_ino, f.read_text()) for f in files if f.exists()]
        done = run("sh", str(setup), "add", *map(str, files))
        self.assertEqual(done.stderr, "")
        self.assertEqual([(f.stat().st_ino, f.read_text()) for f in files if f.exists()], before)

    def sign_in(self, password, runtime="/run/user/4242"):
        self.record.unlink(missing_ok=True)
        done = subprocess.run([str(BUILD / "open-session"), "luma-kt-session", USER, runtime],
                              input=password + "\n", capture_output=True, text=True, timeout=60)
        self.assertNotIn("prompt:", done.stdout)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(self.record.read_text()) if self.record.exists() else None

    def put_back(self, aside, credential):
        shutil.move(aside, credential)  # a copy, root's, where /tmp is its own file system
        os.chown(credential, self.account.pw_uid, self.account.pw_gid)

    def test_9b_password_sign_in_runs_the_helper_only_with_the_right_password(self):
        current = NEWER  # set by test 8
        seen = self.sign_in(current)
        self.assertIsNotNone(seen)
        self.assertEqual(seen["argv"], ["--pam-login"])
        self.assertEqual(seen["length"], len(current))
        env = seen["env"]
        self.assertEqual((env["PAM_TYPE"], env["PAM_USER"]), ("open_session", USER))
        self.assertEqual(env["XDG_RUNTIME_DIR"], "/run/user/4242")
        self.assertEqual(env["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/run/user/4242/bus")
        self.assertFalse({"HOME", "DISPLAY"} & set(env))
        # A password that is not the account's, none, or no session: nothing runs.
        self.assertIsNone(self.sign_in(OLD))
        self.assertIsNone(self.sign_in(""))
        self.assertIsNone(self.sign_in(current, runtime="-"))
        self.assertIsNone(self.sign_in(current, runtime="relative/run"))

    def test_9c_password_sign_in_without_slots_runs_nothing(self):
        credential = self.state / "login.cred"
        aside = self.work / "login.cred.aside"
        shutil.move(credential, aside)
        try:
            self.assertIsNone(self.sign_in(NEWER))
        finally:
            self.put_back(aside, credential)

    def test_9e_an_automatic_sign_in_without_slots_runs_the_helper(self):
        """Automatic sign-in turned on, never sealed: the next password sign-in seals it."""
        credential = self.state / "login.cred"
        aside = self.work / "login.cred.aside"
        shutil.move(credential, aside)
        try:
            for enable, user, runs in (("True", USER, True), ("false", USER, False),
                                       ("True", "someone-else", False)):
                self.gdm_conf.write_text(f"[daemon]\nAutomaticLoginEnable = {enable}\n"
                                         f"AutomaticLogin={user}\n\n[security]\n")
                seen = self.sign_in(NEWER)
                self.assertEqual(seen is not None, runs, (enable, user))
                if seen is not None:
                    self.assertEqual(seen["argv"], ["--pam-login"])
            self.assertIsNone(self.sign_in(OLD))  # still only the account's own password
        finally:
            self.gdm_conf.write_text("")
            self.put_back(aside, credential)

    # -- the lock screen -------------------------------------------------------
    def unlock_screen(self, password):
        """gdm's reauthentication: (accepted, whether pam_gnome_keyring's line was reached)."""
        self.reached.unlink(missing_ok=True)
        done = subprocess.run([str(BUILD / "open-session"), "luma-kt-unlock", USER, "-", "unlock"],
                              input=password + "\n", capture_output=True, text=True, timeout=60)
        self.assertNotIn("prompt:", done.stdout)
        return done.returncode == 0, self.reached.exists()

    def running_session(self):
        """The account's runtime directory, its keyring daemon's socket in it."""
        base = self.runtime / str(self.account.pw_uid)
        shutil.rmtree(base, ignore_errors=True)
        sockets = []
        for name in ("keyring", "luma-keyring"):
            (base / name).mkdir(parents=True)
            os.chown(base / name, self.account.pw_uid, self.account.pw_gid)
        for name in ("keyring/control",):
            listener = socket.socket(socket.AF_UNIX)
            listener.bind(str(base / name))
            os.chown(base / name, self.account.pw_uid, self.account.pw_gid)
            sockets.append(listener)
        self.addCleanup(lambda: [s.close() for s in sockets] and shutil.rmtree(base, ignore_errors=True))
        return base

    def test_9f_the_lock_screen_never_makes_a_keyring(self):
        keyring = self.home / ".local/share/keyrings/login.keyring"
        self.assertFalse(keyring.exists())
        # No session: a sign-in, where pam_gnome_keyring keeps the password for its session phase.
        shutil.rmtree(self.runtime / str(self.account.pw_uid), ignore_errors=True)
        self.assertEqual(self.unlock_screen(NEWER), (True, True))
        self.assertEqual(self.unlock_screen(OLD), (False, True))
        # A session with its keyring daemon and no login keyring: the line is stepped over,
        # and what the step returns changes nothing about who gets in.
        self.running_session()
        self.assertEqual(self.unlock_screen(NEWER), (True, False))
        self.assertEqual(self.unlock_screen(OLD), (False, False))
        self.assertEqual(self.unlock_screen(""), (False, False))
        # With a login keyring, pam_gnome_keyring opens it as always.
        run("install", "-d", "-o", USER, str(keyring.parent))
        keyring.write_text("a keyring")
        try:
            self.assertEqual(self.unlock_screen(NEWER), (True, True))
        finally:
            keyring.unlink()

    def test_9g_an_accepted_password_reaches_the_session_that_wants_it(self):
        base = self.running_session()
        listener = (
            "import os, socket, sys\n"
            "s = socket.socket(socket.AF_UNIX); s.bind(sys.argv[1]); s.listen(1); s.settimeout(float(sys.argv[2]))\n"
            "print('ready', flush=True)\n"
            "try:\n    c, _ = s.accept()\nexcept TimeoutError:\n    print('nothing'); raise SystemExit\n"
            "import struct\n"
            "print(struct.unpack('3i', c.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1], "
            "len(c.makefile('rb').read()))\n")

        def heard(password, as_user=USER, seconds="2"):
            path = base / "luma-keyring" / "unlock"
            path.unlink(missing_ok=True)
            if as_user != USER:
                os.chmod(base / "luma-keyring", 0o777)
            child = subprocess.Popen(["runuser", "-u", as_user, "--", "python3", "-c", listener, str(path), seconds],
                                     stdout=subprocess.PIPE, text=True)
            try:
                self.assertEqual(child.stdout.readline(), "ready\n")
                started = time.monotonic()
                self.unlock_screen(password)
                self.assertLess(time.monotonic() - started, 10)
                return child.communicate(timeout=20)[0].strip()
            finally:
                child.kill()

        def module_log():
            done = subprocess.run(["journalctl", "--no-pager", "-n", "15", "-g", "pam_luma_keyring"],
                                  capture_output=True, text=True)
            return done.stdout + done.stderr

        wants = base / "luma-keyring" / "wants-password"
        self.assertEqual(heard(NEWER), "nothing")          # the session did not say it wants one
        wants.touch()
        self.assertEqual(heard(NEWER), "nothing")          # nor did the account (root's file)
        os.chown(wants, self.account.pw_uid, self.account.pw_gid)
        self.assertEqual(heard(NEWER), f"0 {len(NEWER) + 1}", module_log())  # from root, with its NUL
        self.assertEqual(heard(OLD), "nothing")            # a password that was refused
        self.assertEqual(heard(NEWER, as_user="nobody"), "nothing")  # another account's socket

    def test_9d_the_real_helper_without_a_session_bus_changes_nothing(self):
        before = sorted(p.name for p in self.state.iterdir())
        done = subprocess.run([str(self.helper), "--pam-login"], input=NEWER,
                              env={"PATH": "/usr/bin", "PAM_TYPE": "open_session", "PAM_USER": USER,
                                   "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent/bus"},
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertEqual(sorted(p.name for p in self.state.iterdir()), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
