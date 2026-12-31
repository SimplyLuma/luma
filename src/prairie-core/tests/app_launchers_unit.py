# SPDX-License-Identifier: Apache-2.0
"""Where an app is installed, nothing opens the system's own copy of it: not a notification, not another app."""
import ast
from pathlib import Path
import re
import runpy
import sys
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PHONE = ROOT / "bin/prairie-phone"
#: Phone is left out by name: a call waits for nothing (see test_phone_opens_the_systems_copy).
WINDOWS = {path.name: path for path in sorted((ROOT / "bin").glob("prairie-*"))
           if not path.name.endswith("-daemon") and path.name not in ("prairie-clock-alarm", PHONE.name)}


class Opened(BaseException):
    pass


def run(path: Path, *arguments, owned=True):
    """What the launcher does first: ("installed", id) or ("system", module)."""
    def launch_if_owned(app_id):
        asked.append(app_id)
        if owned: raise Opened("installed", app_id)

    def module(name, **content):
        made = types.ModuleType(name); made.__dict__.update(content); return made

    class Windows:
        """prairie_apps with nothing in it but names: whose main() is reached."""
        def find_spec(self, name, *_rest):
            if name.startswith("prairie_apps."):
                import importlib.machinery
                return importlib.machinery.ModuleSpec(name, self)
        def create_module(self, spec): return None
        def exec_module(self, made):
            def main(*_arguments): raise Opened("system", made.__name__.removeprefix("prairie_apps."))
            made.main = main

    asked, finder = [], Windows()
    package = module("prairie_apps", __path__=[])
    stubs = {"luma_installer": module("luma_installer", __path__=[]), "prairie_apps": package,
             "luma_installer.native_app_roles": module("luma_installer.native_app_roles", launch_if_owned=launch_if_owned)}
    kept = {name for name in sys.modules}
    with mock.patch.dict(sys.modules, stubs), mock.patch.object(sys, "argv", [str(path), *arguments]), \
            mock.patch.object(sys, "meta_path", [finder, *sys.meta_path]):
        for name in [name for name in kept if name.startswith("prairie_apps.")]: sys.modules.pop(name)
        try: runpy.run_path(str(path), run_name="__main__")
        except Opened as opened: return opened.args, asked
    raise AssertionError(f"{path.name} opened nothing")


@unittest.skipIf(Path("/.flatpak-info").exists(), "in a sandbox the app is the installed one")
class Launchers(unittest.TestCase):
    def test_a_window_is_the_installed_apps(self):
        self.assertGreaterEqual(len(WINDOWS), 10)
        for name, path in WINDOWS.items():
            for arguments in ((), ("--conversation=account:made-up|chat.one",), ("sms:+12025550100",)):
                with self.subTest(name, arguments=arguments):
                    (kind, app), asked = run(path, *arguments)
                    self.assertEqual(kind, "installed")
                    self.assertEqual(app.rsplit(".", 1)[1].lower(), name.removeprefix("prairie-").replace("-", ""))

    def test_without_an_installed_app_the_systems_copy_opens(self):
        for name, path in WINDOWS.items():
            with self.subTest(name):
                (kind, _module), asked = run(path, owned=False)
                self.assertEqual((kind, len(asked)), ("system", 1))

    def test_agents_and_the_alarm_service_stay_the_systems(self):
        for name in ("calendar", "clock", "messages", "phone"):
            opened, asked = run(ROOT / f"bin/prairie-{name}", "--agent")
            self.assertEqual((opened, asked), (("system", f"{name}_agent"), []))
        self.assertEqual(run(WINDOWS["prairie-clock"], "--gapplication-service"), (("system", "clock"), []))

    def test_phone_opens_the_systems_copy(self):
        """Its window carries a call's sound and Hang Up, so it can't wait for the checks of an installed app
        or end in a repair window."""
        for arguments in ((), ("--call", "tel:+12025550100"), ("tel:+12025550100",)):
            with self.subTest(arguments):
                self.assertEqual(run(PHONE, *arguments), (("system", "phone"), []))

    def test_everything_that_opens_an_app_goes_through_a_launcher(self):
        """A notification and another app start prairie-NAME, never the window's module."""
        found = set()
        for path in (ROOT / "prairie_apps").glob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Call) and (getattr(node.func, "id", "") == "launch_app" or
                                                   getattr(node.func, "attr", "") == "_launch_core_app"):
                    text = ast.unparse(node)
                    names = re.findall(r"'(prairie-[a-z-]+)'", text)
                    self.assertEqual(len(names), 1, f"{path.name}: {text}")
                    found.add(names[0])
        self.assertIn("prairie-messages", found)
        self.assertEqual(found - set(WINDOWS), {PHONE.name})


try:
    from luma_installer import native_app_roles as roles
except ModuleNotFoundError:  # in the source tree it is the folder beside; the package's check has it installed
    sys.path.insert(0, str(ROOT.parent / "luma-installer"))
    from luma_installer import native_app_roles as roles


@unittest.skipIf(Path("/.flatpak-info").exists(), "in a sandbox the app is the installed one")
class AppNotThere(unittest.TestCase):
    """The same launchers with the real check behind them: an app that is missing, or being updated."""

    def open(self, name, answers):
        """(what happened, the waits): what the check says each time it is asked is in answers."""
        import gi
        import gi.repository
        happened, waits = [], []
        flatpak = types.SimpleNamespace(Installation=types.SimpleNamespace(new_system=lambda _cancellable: None))
        def replaced(_program, command): raise Opened("installed", tuple(command))
        with mock.patch.object(gi, "require_version"), mock.patch.object(gi.repository, "Flatpak", flatpak, create=True), \
                mock.patch.object(roles, "required", return_value=True), mock.patch.object(roles, "installed", side_effect=answers), \
                mock.patch.object(roles, "show_repair", lambda app, code: happened.append((app.rsplit(".", 1)[1], code))), \
                mock.patch("os.execv", replaced), mock.patch("time.sleep", waits.append), \
                mock.patch("sys.stderr"), mock.patch.object(sys, "argv", [name, "--conversation=account:made-up|chat.one"]):
            try: runpy.run_path(str(WINDOWS[name]), run_name="__main__")
            except Opened as opened: happened.append(opened.args)
            except SystemExit as ended: happened.append(ended.code)
        return happened, waits

    def test_a_missing_app_says_so_at_once(self):
        for name in WINDOWS:
            with self.subTest(name):
                happened, waits = self.open(name, roles.RoleProblem("not-installed", "it is not installed"))
                self.assertEqual((happened[0][1:], happened[1:], waits), (("not-installed",), [1], []))
                self.assertEqual(happened[0][0].lower(), name.removeprefix("prairie-").replace("-", ""))

    def test_an_app_being_updated_is_waited_for_and_gets_the_click(self):
        ref = types.SimpleNamespace(format_ref=lambda: "app/org.projectluma.Messages/x86_64/beta")
        happened, waits = self.open("prairie-messages", [OSError("deploying"), OSError("deploying"), ref])
        self.assertEqual(happened, [("installed", ("flatpak", "run", "--system", ref.format_ref(),
                                                   "--conversation=account:made-up|chat.one"))])
        self.assertEqual(waits, list(roles.RETRY_SECONDS[:2]))

    def test_an_update_that_does_not_end_ends_the_waiting(self):
        happened, waits = self.open("prairie-messages", OSError("deploying"))
        self.assertEqual((happened, sum(waits) <= 5), ([("Messages", "unknown"), 1], True))


if __name__ == "__main__":
    unittest.main()
