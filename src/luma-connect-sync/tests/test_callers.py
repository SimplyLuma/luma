# SPDX-License-Identifier: Apache-2.0
"""Who may call Luma Connect Sync: the real process checks, on real processes and real pidfds.

The scope a caller runs in names nobody; the program it runs does, compared by inode with a root-owned file. A pid
that is gone or reused by the time /proc has been read is refused, never mistaken for the caller."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from luma_connect_sync import callers  # noqa: E402

LINUX = sys.platform.startswith("linux") and hasattr(os, "pidfd_open")
PYTHON = os.path.realpath(sys.executable)
UID = os.getuid()
# The label a Luma desktop gives the Shell, Settings and the person's programs (measured on a nightly VM).
DESKTOP_LABEL = "unconfined_u:unconfined_r:unconfined_t:s0-s0:c0.c1023"


def _own_label() -> str:
    try:
        return Path("/proc/self/attr/current").read_text().strip("\0\n ")
    except OSError:
        return ""


# In a labelled build container (podman, container_t; where rpmbuild runs %check) every process carries one label,
# the one the rules refuse. These tests are about programs and pids, so there they read a caller as a desktop session
# labels it; the label rules have their own tests (test_the_bus_label_and_user).
IN_BUILD_CONTAINER = ":container_t:" in _own_label()


def facts(pid: int) -> dict:
    found = callers.facts(pid)
    if IN_BUILD_CONTAINER and found["label"] == _own_label():
        found["label"] = DESKTOP_LABEL
    return found


def sleeper(program: str = PYTHON) -> subprocess.Popen:
    child = subprocess.Popen([program, "-c", "import time; time.sleep(60)"])
    for _ in range(100):            # until it runs the program, not the fork of this one
        try:
            if os.readlink(f"/proc/{child.pid}/exe").startswith(program):
                break
        except OSError:
            pass
        time.sleep(0.02)
    return child


@unittest.skipUnless(LINUX, "needs Linux /proc and pidfds")
class Programs(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="lcs-callers-"))
        self.children: list[subprocess.Popen] = []

    def tearDown(self) -> None:
        for child in self.children:
            child.kill()
            child.wait()
        shutil.rmtree(self.root, ignore_errors=True)

    def run_copy(self) -> tuple[subprocess.Popen, Path]:
        copy = self.root / "gnome-shell"
        shutil.copy2(PYTHON, copy)
        child = sleeper(str(copy))
        self.children.append(child)
        return child, copy

    def test_the_program_is_named_by_its_file(self) -> None:
        if os.stat(PYTHON).st_uid != 0:
            self.skipTest("needs a root-owned python")
        found = facts(os.getpid())
        self.assertEqual(callers.sandbox_reason(found), "")
        self.assertEqual(callers.required_name(found, trusted={PYTHON: "org.gnome.Shell"}), "org.gnome.Shell")
        self.assertIsNone(callers.required_name(found, trusted={"/usr/bin/gnome-shell": "org.gnome.Shell"}),
                          "a host program in the person's session that isn't the Shell or Settings")

    def test_a_copy_under_the_same_name_is_not_the_program(self) -> None:
        child, copy = self.run_copy()
        found = facts(child.pid)
        self.assertTrue(found["exe"].endswith("/gnome-shell"))
        self.assertIsNone(callers.required_name(found, trusted={"/usr/bin/gnome-shell": "org.gnome.Shell", PYTHON: ""}),
                          "another file, whatever it is called")
        if UID != 0:   # as root (rpmbuild's %check) the copy is root's too
            self.assertIsNone(callers.required_name(found, trusted={str(copy): "org.gnome.Shell"}),
                              "a file the person owns is never trusted")
        self.assertEqual(callers.required_name(found, trusted={str(copy): "org.gnome.Shell"}, root_uid=UID), "org.gnome.Shell")

    def test_a_program_replaced_by_an_update_while_it_runs(self) -> None:
        child, copy = self.run_copy()
        copy.unlink()
        found = facts(child.pid)
        self.assertTrue(found["exe"].endswith(" (deleted)"))
        self.assertEqual(callers.required_name(found, trusted={str(copy): ""}, root_uid=UID), "", "the file that was there")
        copy.write_bytes(b"#!/bin/sh\n")
        os.chmod(copy, 0o755)
        self.assertEqual(callers.required_name(found, trusted={str(copy): ""}, root_uid=UID), "", "and still once the new file is in place")
        if UID != 0:
            self.assertIsNone(callers.required_name(found, trusted={str(copy): ""}), "never a file the person owned")

    @unittest.skipIf(UID == 0, "root reads a non-dumpable process's /proc entries")
    def test_a_process_that_hides_itself_is_refused(self) -> None:
        child = subprocess.Popen([PYTHON, "-c", "import ctypes, sys, time; ctypes.CDLL(None).prctl(4, 0, 0, 0, 0); "
                                  "print('hidden', flush=True); time.sleep(60)"], stdout=subprocess.PIPE, text=True)
        self.children.append(child)
        self.assertEqual(child.stdout.readline().strip(), "hidden")
        found = facts(child.pid)
        self.assertIsNone(found["exe"], "a non-dumpable process doesn't show its program")
        self.assertEqual(callers.sandbox_reason(found), "unreadable process")
        self.assertIsNone(callers.required_name(found, trusted={PYTHON: "org.gnome.Shell"}, extra=(PYTHON,)))

    def test_a_writable_program_is_not_trusted(self) -> None:
        child, copy = self.run_copy()
        os.chmod(copy, 0o777)
        self.assertIsNone(callers.required_name(facts(child.pid), trusted={str(copy): ""}, root_uid=UID))


@unittest.skipUnless(LINUX, "needs Linux /proc and pidfds")
class PidReuse(unittest.TestCase):
    """The pidfd from the broker is checked before and after the /proc reads."""

    def check(self, pid: int, pidfd: int, *, trusted_only: bool = True, label: str = DESKTOP_LABEL, owner: str = ":1.5", **kw):
        return callers.refusal(lambda: (UID, pid, pidfd, label), trusted_only=trusted_only, name_owner=lambda _name: owner,
                               sender=":1.5", extra=(PYTHON,), root_uid=os.stat(PYTHON).st_uid, **kw)

    def test_the_caller_still_running_is_admitted(self) -> None:
        self.assertEqual(self.check(os.getpid(), os.pidfd_open(os.getpid())), ("", "", os.getpid()))

    def test_a_caller_that_has_exited_is_refused(self) -> None:
        child = sleeper()
        fd = os.pidfd_open(child.pid)
        child.kill()
        child.wait()
        kind, why, _pid = self.check(child.pid, fd)
        self.assertEqual((kind, why), ("sandbox", "process gone"))

    def test_a_pid_reused_while_proc_was_read_is_refused(self) -> None:
        # The broker's pidfd stops pointing at the pid between the two checks: whatever /proc said was someone else.
        answers = iter([os.getpid(), 0])
        kind, why, _pid = self.check(os.getpid(), os.pidfd_open(os.getpid()), read_pidfd=lambda _fd: next(answers))
        self.assertEqual((kind, why), ("sandbox", "process gone"))

    def test_a_pidfd_for_another_process_is_refused(self) -> None:
        child = sleeper()
        try:
            kind, why, _pid = self.check(os.getpid(), os.pidfd_open(child.pid))
            self.assertEqual((kind, why), ("sandbox", "process gone"))
        finally:
            child.kill()
            child.wait()

    def test_without_a_pidfd_keys_stay_out_of_reach(self) -> None:
        self.assertEqual(self.check(os.getpid(), -1)[:2], ("not_trusted", "the bus gave no pidfd"))
        self.assertEqual(self.check(os.getpid(), -1, trusted_only=False), ("", "", os.getpid()), "the start time stands in for reading the state")

    def test_the_pidfd_is_closed(self) -> None:
        fd = os.pidfd_open(os.getpid())
        self.check(os.getpid(), fd)
        with self.assertRaises(OSError):
            os.fstat(fd)

    def test_the_bus_label_and_user(self) -> None:
        self.assertEqual(self.check(os.getpid(), os.pidfd_open(os.getpid()), label="system_u:system_r:luma_application.process:s0:c1,c2")[:2],
                         ("sandbox", "application domain"))
        kind, why, _pid = callers.refusal(lambda: (UID + 1, os.getpid(), -1, ""), trusted_only=False, name_owner=lambda _n: "",
                                          sender=":1.5")
        self.assertEqual((kind, why), ("sandbox", "another user or no process"))

    def test_a_trusted_program_must_own_its_bus_name(self) -> None:
        def ask(owner: str):
            return callers.refusal(lambda: (UID, os.getpid(), os.pidfd_open(os.getpid()), DESKTOP_LABEL), trusted_only=True,
                                   name_owner=lambda _n: owner, sender=":1.5", trusted={PYTHON: "org.gnome.Shell"},
                                   root_uid=os.stat(PYTHON).st_uid)
        self.assertEqual(ask(":1.5")[:2], ("", ""))
        self.assertEqual(ask(":1.99")[:2], ("not_trusted", "does not own org.gnome.Shell"))

    def test_no_credentials(self) -> None:
        def broken():
            raise RuntimeError("no broker")
        self.assertEqual(callers.refusal(broken, trusted_only=False, name_owner=lambda _n: "", sender=":1.5")[0], "sandbox")


class SessionProviders(unittest.TestCase):
    """The shell comes from the session providers (/usr/lib/luma-os/session-shells.d): GNOME's file admits what
    the built-in list always did; another provider's shell is admitted as itself, owning its name; nothing else."""
    TODAY = {"/usr/bin/gnome-shell": "org.gnome.Shell", "/usr/bin/phosh": "sm.puri.Phosh",
             "/usr/libexec/phosh": "sm.puri.Phosh", "/usr/bin/gnome-control-center": "org.gnome.Settings"}
    GNOME = "Desktops=gnome;GNOME\nBusName=org.gnome.Shell\nExecutables=/usr/bin/gnome-shell\n"

    def setUp(self) -> None:
        self.folder = Path(tempfile.mkdtemp(prefix="lcs-shells-"))
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.folder.chmod(0o755)
        (self.folder / "gnome.conf").write_text(self.GNOME)

    def test_gnome_is_unchanged(self) -> None:
        self.assertEqual(dict(callers.TRUSTED_EXECUTABLES), self.TODAY)
        self.assertEqual(callers.trusted_executables(self.folder, root_uid=UID), self.TODAY)
        self.assertEqual(callers.trusted_executables(self.folder / "missing", root_uid=UID), self.TODAY)

    @unittest.skipUnless(LINUX, "needs Linux /proc and pidfds")
    def test_another_providers_shell_is_admitted_and_others_refused(self) -> None:
        root = os.stat(PYTHON).st_uid       # the "shell" is the running python, owned by root where it is installed
        (self.folder / "plasma.conf").write_text(f"Desktops=KDE\nBusName=org.kde.plasmashell\nExecutables={PYTHON}\n")
        trusted = callers.trusted_executables(self.folder, root_uid=UID)
        self.assertEqual(trusted, {**self.TODAY, PYTHON: "org.kde.plasmashell"})

        def ask(owner: str, trusted=trusted):
            return callers.refusal(lambda: (UID, os.getpid(), os.pidfd_open(os.getpid()), DESKTOP_LABEL),
                                   trusted_only=True, name_owner=lambda name: owner if name == "org.kde.plasmashell" else "",
                                   sender=":1.5", trusted=trusted, root_uid=root)
        self.assertEqual(ask(":1.5")[:2], ("", ""))
        self.assertEqual(ask(":1.99")[:2], ("not_trusted", "does not own org.kde.plasmashell"))
        # Without the provider the same program is not the Shell.
        self.assertEqual(ask(":1.5", trusted=self.TODAY)[:2], ("not_trusted", "not the Shell or Settings"))


class Approvers(unittest.TestCase):
    """Luma's approvals agent (Approvers= in luma-approvals.conf) answers the join approvals only, checked as the
    Shell is: its own root-owned program, owning its name."""
    APPROVER = "Label=Luma approvals\nBusName=org.projectluma.Approvals\nApprovers=/usr/libexec/luma-approvals\n"

    def setUp(self) -> None:
        self.folder = Path(tempfile.mkdtemp(prefix="lcs-approvers-"))
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.folder.chmod(0o755)
        (self.folder / "gnome.conf").write_text(SessionProviders.GNOME)

    def test_without_the_agent_nothing_changes(self) -> None:
        self.assertEqual(callers.session_approvers(self.folder, root_uid=UID), {})
        self.assertEqual(callers.trusted_executables(self.folder, root_uid=UID), SessionProviders.TODAY)

    def test_the_agent_is_an_approver_and_never_a_shell(self) -> None:
        (self.folder / "luma-approvals.conf").write_text(self.APPROVER)
        self.assertEqual(callers.session_approvers(self.folder, root_uid=UID),
                         {"/usr/libexec/luma-approvals": "org.projectluma.Approvals"})
        self.assertEqual(callers.trusted_executables(self.folder, root_uid=UID), SessionProviders.TODAY)
        # An approver file can't name the Shell or Settings (or rename them).
        (self.folder / "a.conf").write_text("BusName=org.example.A\nApprovers=/usr/bin/gnome-shell;/usr/bin/gnome-control-center\n")
        self.assertEqual(callers.session_approvers(self.folder, root_uid=UID),
                         {"/usr/libexec/luma-approvals": "org.projectluma.Approvals"})
        (self.folder / "luma-approvals.conf").chmod(0o666)
        self.assertEqual(callers.session_approvers(self.folder, root_uid=UID), {})

    def test_the_service_offers_the_approvers_for_join_approvals_only(self) -> None:
        from luma_connect_sync import service
        self.assertEqual(service.APPROVAL_METHODS, {"ListJoinRequests", "ApproveJoin", "DenyJoin"})
        self.assertFalse({"RevealRecoveryKey", "ReplaceRecoveryKey", "RemoveDevice", "GetClipboard"} & service.APPROVAL_METHODS)

    @unittest.skipUnless(LINUX, "needs Linux /proc and pidfds")
    def test_an_approver_owning_its_name_answers_an_approval_method(self) -> None:
        root = os.stat(PYTHON).st_uid       # the running python stands in for /usr/libexec/luma-approvals

        def ask(owner: str, approvers):
            return callers.refusal(lambda: (UID, os.getpid(), os.pidfd_open(os.getpid()), DESKTOP_LABEL),
                                   trusted_only=True, name_owner=lambda name: owner if name == "org.projectluma.Approvals" else "",
                                   sender=":1.5", trusted=SessionProviders.TODAY, root_uid=root, approvers=approvers)
        approvers = {PYTHON: "org.projectluma.Approvals"}
        self.assertEqual(ask(":1.5", approvers)[:2], ("", ""))
        self.assertEqual(ask(":1.99", approvers)[:2], ("not_trusted", "does not own org.projectluma.Approvals"))
        # Any other method (no approvers offered): the same program is not trusted.
        self.assertEqual(ask(":1.5", None)[:2], ("not_trusted", "not the Shell or Settings"))


@unittest.skipUnless(LINUX, "needs Linux /proc and pidfds")
class DbusActivatedSettings(unittest.TestCase):
    """Settings started by D-Bus activation runs in dbus-:1.2-org.gnome.Settings@0.service, a unit no name prefix
    matched. The program and owning org.gnome.Settings decide, not the unit."""
    CGROUP = "0::/user.slice/user-1000.slice/user@1000.service/app.slice/dbus-:1.2-org.gnome.Settings@0.service\n"

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="lcs-callers-"))
        self.program = self.root / "gnome-control-center"
        shutil.copy2(PYTHON, self.program)
        self.child = sleeper(str(self.program))
        real = callers.facts
        self.facts = lambda pid, proc=callers.PROC: {**real(pid, proc), "cgroup": self.CGROUP, "label": DESKTOP_LABEL}

    def tearDown(self) -> None:
        self.child.kill()
        self.child.wait()
        shutil.rmtree(self.root, ignore_errors=True)

    def ask(self, owner: str) -> tuple[str, str, int]:
        pid = self.child.pid
        with mock.patch.object(callers, "facts", self.facts):
            return callers.refusal(lambda: (UID, pid, os.pidfd_open(pid), DESKTOP_LABEL),
                                   trusted_only=True, name_owner=lambda name: owner if name == "org.gnome.Settings" else "",
                                   sender=":1.317", trusted={str(self.program): callers.TRUSTED_EXECUTABLES["/usr/bin/gnome-control-center"]},
                                   root_uid=UID)

    def test_settings_is_bound_to_its_bus_name(self) -> None:
        self.assertEqual(callers.TRUSTED_EXECUTABLES["/usr/bin/gnome-control-center"], "org.gnome.Settings")

    def test_activated_settings_owning_its_name_is_admitted(self) -> None:
        found = self.facts(self.child.pid)
        self.assertEqual(callers.sandbox_reason(found), "")
        self.assertEqual(self.ask(":1.317"), ("", "", self.child.pid))

    def test_usr_laid_over_while_it_runs(self) -> None:
        """A Mod or Android added without a restart: the same program has another inode at its path. Other bytes there, or a
        file somebody else could write, are still refused."""
        moved = self.program.with_name("before")
        self.program.rename(moved)
        shutil.copy2(moved, self.program)
        real = self.facts
        self.facts = lambda pid, proc=callers.PROC: {**real(pid, proc), "exe": str(self.program)}
        self.assertEqual(self.ask(":1.317"), ("", "", self.child.pid))
        self.program.chmod(0o775)
        self.assertNotEqual(self.ask(":1.317")[0], "")
        self.program.chmod(0o755)
        with self.program.open("r+b") as file:
            file.write(b"other")
        self.assertNotEqual(self.ask(":1.317")[0], "")

    def test_the_same_program_without_the_name_is_refused(self) -> None:
        self.assertEqual(self.ask(":1.99")[:2], ("not_trusted", "does not own org.gnome.Settings"))
        self.assertEqual(self.ask("")[:2], ("not_trusted", "does not own org.gnome.Settings"))


class PreparedSettings(DbusActivatedSettings):
    """A handheld prepares Settings ahead of time (luma-native-app-prewarm) in app-luma-prepared-settings.scope:
    the FP6's Settings Sync page was refused as an "application scope". Program and bus name decide here too."""
    CGROUP = "0::/user.slice/user-1000.slice/user@1000.service/app.slice/app-luma-prepared-settings.scope\n"

    def test_a_luma_sandbox_in_a_prepared_scope_is_refused(self) -> None:
        sandboxed = {**self.facts(self.child.pid), "label": "unconfined_u:unconfined_r:luma_application.process:s0"}
        self.assertEqual(callers.sandbox_reason(sandboxed), "application domain")
        nested = {**self.facts(self.child.pid), "cgroup": self.CGROUP.strip() + "/app-luma-org.example.App-1.scope"}
        self.assertEqual(callers.sandbox_reason(nested), "application scope")

    def test_another_program_in_a_prepared_scope_is_not_trusted(self) -> None:
        pid = self.child.pid
        with mock.patch.object(callers, "facts", self.facts):
            answer = callers.refusal(lambda: (UID, pid, os.pidfd_open(pid), DESKTOP_LABEL), trusted_only=True,
                                     name_owner=lambda name: ":1.317", sender=":1.317",
                                     trusted={"/usr/bin/gnome-control-center": "org.gnome.Settings"}, root_uid=UID)
        self.assertEqual(answer[:2], ("not_trusted", "not the Shell or Settings"))

    def test_other_luma_app_scopes_are_still_sandboxes(self) -> None:
        for cgroup in ("/user.slice/app.slice/app-luma-org.example.App-3.scope", "/user.slice/app.slice/app-luma-preparedx.scope"):
            self.assertEqual(callers.sandbox_reason({"cgroup": cgroup, "same_root": True, "same_mnt": True, "flatpak": False,
                                                     "exe": "/x"}), "application scope", cgroup)


class TestMachines(unittest.TestCase):
    """callers.d: only root adds a program; the fixture variable only reaches a service run from a source tree."""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="lcs-callers-d-"))
        self.folder = self.root / "callers.d"
        self.folder.mkdir()
        os.chmod(self.folder, 0o755)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def write(self, name: str, text: str, mode: int = 0o644) -> Path:
        path = self.folder / name
        path.write_text(text)
        os.chmod(path, mode)
        return path

    def test_root_owned_files(self) -> None:
        self.write("10-test.conf", "# test VM\n/usr/bin/gdbus\nrelative/ignored\n")
        self.write("20-open.conf", "/usr/bin/evil\n", 0o666)
        os.symlink(self.folder / "10-test.conf", self.folder / "30-link.conf")
        self.write("40-other.txt", "/usr/bin/other\n")
        source = "/usr/lib/python3/site-packages/luma_connect_sync/callers.py"
        self.assertEqual(callers.extra_callers(self.folder, service_file=source, environment={}, root_uid=UID), ("/usr/bin/gdbus",))
        if UID != 0:
            self.assertEqual(callers.extra_callers(self.folder, service_file=source, environment={}), (),
                             "files the person owns add nobody")
        os.chmod(self.folder, 0o777)
        self.assertEqual(callers.extra_callers(self.folder, service_file=source, environment={}, root_uid=UID), (), "nor an open folder")

    def test_fixture_variable(self) -> None:
        environment = {callers.FIXTURE_ENV: "/opt/test/python:relative"}
        self.assertEqual(callers.extra_callers(self.root / "none", service_file="/usr/lib/python3/site-packages/luma_connect_sync/callers.py",
                                               environment=environment), (), "the installed service never reads it")
        self.assertEqual(callers.extra_callers(self.root / "none", service_file=HERE.parent / "luma_connect_sync/callers.py",
                                               environment=environment), () if UID == 0 else ("/opt/test/python",),
                         "a service running as root never reads it")
        if os.getuid() != 0 and os.stat("/etc/passwd").st_uid == 0:
            # A root-owned copy outside /usr (pip into /usr/local, which is /var/usrlocal on Luma) is installed, not a checkout.
            self.assertEqual(callers.extra_callers(self.root / "none", service_file="/etc/passwd", environment=environment), ())


class UnitFile(unittest.TestCase):
    """Sandboxing options in a user unit give the service its own user namespace (systemd adds PrivateUsers), where
    every caller's /proc entries are unreadable: the real Shell and Settings would be refused. Measured under the
    user manager: the unit as shipped runs in the host namespace and reads the caller; with ProtectSystem and
    PrivateTmp it reads nothing."""

    NAMESPACING = ("PrivateUsers", "ProtectSystem", "ProtectHome", "PrivateTmp", "PrivateDevices", "PrivateNetwork",
                   "PrivateIPC", "PrivateMounts", "ProtectKernel", "ProtectControlGroups", "ProtectHostname", "ProtectClock",
                   "ProtectProc", "ProcSubset", "ReadOnlyPaths", "ReadWritePaths", "InaccessiblePaths", "ExecPaths",
                   "NoExecPaths", "TemporaryFileSystem", "BindPaths", "BindReadOnlyPaths", "RootDirectory", "RootImage",
                   "MountAPIVFS", "LogsDirectory", "StateDirectory", "CacheDirectory", "RuntimeDirectory", "ConfigurationDirectory",
                   "DynamicUser", "NetworkNamespacePath", "IPCNamespacePath")

    def test_the_service_shares_the_session_namespaces(self) -> None:
        unit = (HERE.parent / "data/luma-connect-syncd.service").read_text()
        settings = [line.split("=", 1)[0].strip() for line in unit.splitlines() if "=" in line and not line.lstrip().startswith("#")]
        for key in settings:
            self.assertFalse(key.startswith(self.NAMESPACING), f"{key} would hide every caller from callers.py")

    def test_the_unit_keeps_descriptors_for_the_next_start(self) -> None:
        """Without these the user manager drops the apps' subscriptions with the process (apps_api/kept.py)."""
        unit = (HERE.parent / "data/luma-connect-syncd.service").read_text().splitlines()
        self.assertLessEqual({"NotifyAccess=main", "FileDescriptorStorePreserve=yes"}, set(unit))
        self.assertTrue(any(line.startswith("FileDescriptorStoreMax=") for line in unit))


class LumaConnectTurnsSyncOn(unittest.TestCase):
    def test_only_luma_connect_the_shell_and_settings_get_a_new_key(self) -> None:
        """TurnOn answers with the words of the key it makes: no other program outside a sandbox, and no other app."""
        from luma_connect_sync import service
        asks = {"TurnOn", "RecoveryKeySaved", "ReplaceRecoveryKey", "RequestJoin", "GetJoin", "ConfirmJoin", "JoinWithRecoveryKey"}
        self.assertLessEqual(asks, service.TRUSTED_ONLY)
        self.assertLessEqual(asks, service.SANDBOXED_CALLERS["org.projectluma.Connect"])
        for app, methods in service.SANDBOXED_CALLERS.items():
            if app != "org.projectluma.Connect":
                self.assertFalse(asks & set(methods), app)
        self.assertFalse({"RevealRecoveryKey", "ApproveJoin", "RemoveDevice", "DeleteAllSyncedData"} & service.SANDBOXED_CALLERS["org.projectluma.Connect"])


if __name__ == "__main__":
    unittest.main()
