"""An app may import only the luma_appkit names its published runtime has,
and only modules of its own packages that it ships."""
import importlib.util
from pathlib import Path
import shlex
import shutil
import tempfile
import textwrap
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("verify_imports", ROOT / "scripts/depot/verify-app-runtime-imports.py")
verify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify)

# A Platform from before luma_appkit.restore (LumaUI API level 12).
OLD_KIT = {
    "__init__.py": '''
        from .commands import Command
        __all__ = ["Command", "install_appkit"]
        def __getattr__(name):
            if name in {"install_lumaui", "LUMAUI_API_LEVEL"}:
                from . import lumaui
                return getattr(lumaui, name)
            raise AttributeError(name)
        ''',
    "commands.py": "class Command: pass\n",
    "lumaui.py": "LUMAUI_API_LEVEL = 12\ndef install_lumaui(): pass\n",
}


class RuntimeImports(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="runtime-imports-"))
        kit = self.root / "runtime/lib/python3.14/site-packages/luma_appkit"
        kit.mkdir(parents=True)
        for name, text in OLD_KIT.items():
            (kit / name).write_text(textwrap.dedent(text))
        self.app = self.root / "app/lib/python3.14/site-packages/demo"
        self.app.mkdir(parents=True)

    def check(self, source):
        (self.app / "main.py").write_text(textwrap.dedent(source))
        return verify.check(self.root / "app", self.root / "runtime")

    def test_a_name_the_runtime_lacks_fails_even_inside_a_method(self):
        report = self.check('''
            class App:
                def do_activate(self):
                    from luma_appkit import restore
                    restore.restore(self)
            ''')
        self.assertEqual([entry["import"] for entry in report["missing"]], ["luma_appkit.restore"])

    def test_a_missing_submodule_fails(self):
        report = self.check("from luma_appkit.agent_readers import Readers\nimport luma_appkit.nowhere\n")
        self.assertEqual(len(report["missing"]), 2)

    def test_names_the_runtime_has_pass(self):
        report = self.check('''
            from luma_appkit import Command, install_appkit, install_lumaui, lumaui
            from luma_appkit.lumaui import LUMAUI_API_LEVEL
            import luma_appkit.commands
            ''')
        self.assertEqual((report["missing"], report["checked"]), ([], 6))

    def test_an_import_with_a_fallback_is_optional(self):
        report = self.check('''
            def restore_kit():
                try:
                    from luma_appkit import restore
                except ImportError:
                    return None
                return restore
            ''')
        self.assertEqual(report["missing"], [])

    def test_shipped_apps_pass_against_this_trees_kit(self):
        kit = ROOT / "src/luma-platform/appkit/luma_appkit"
        runtime = self.root / "tree/lib/python3.14/site-packages"
        runtime.mkdir(parents=True)
        (runtime / "luma_appkit").symlink_to(kit)
        for app in ("src/prairie-core/prairie_apps", "src/luma-viewer/luma_viewer"):
            report = verify.check(ROOT / app, self.root / "tree")
            self.assertEqual(report["missing"], [], app)


def install_recipe(manifest: Path, app: Path):
    """Run a recipe's plain `install` and `cp` of repository files into APP (as /app)."""
    data = yaml.safe_load(manifest.read_text())
    commands = [c for m in data.get("modules", []) if isinstance(m, dict) for c in m.get("build-commands", [])]

    def target(path):
        return app / path[len("/app/"):] if path.startswith("/app/") else None

    for command in commands:
        try:
            words = shlex.split(command)
        except ValueError:
            continue
        steps, step = [], []
        for word in words:
            if word in ("&&", ";", "||"):
                steps.append(step)
                step = []
            else:
                step.append(word)
        steps.append(step)
        for argv in steps:
            if not argv or argv[0] not in ("install", "cp"):
                continue
            flags = [a for a in argv[1:] if a.startswith("-") and not a.startswith("--")]
            args = [a for a in argv[1:] if not a.startswith("-")]
            if argv[0] == "install" and any("d" in f and "D" not in f for f in flags):
                for arg in args:
                    if target(arg):
                        target(arg).mkdir(parents=True, exist_ok=True)
                continue
            if argv[0] == "install" and "-m" in flags and args and args[0].isdigit():
                args = args[1:]
            if len(args) < 2 or target(args[-1]) is None:
                continue
            sources, dest = [ROOT / a for a in args[:-1]], target(args[-1])
            if not all(source.exists() for source in sources):
                continue
            if argv[0] == "install" and any("D" in f for f in flags) and len(sources) == 1 \
                    and not args[-1].endswith("/"):
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(sources[0], dest)
                continue
            if len(sources) > 1 or args[-1].endswith("/"):
                dest.mkdir(parents=True, exist_ok=True)
            for source in sources:
                into = dest / source.name if dest.is_dir() else dest
                into.parent.mkdir(parents=True, exist_ok=True)
                if source.is_dir():
                    shutil.copytree(source, into, dirs_exist_ok=True)
                else:
                    shutil.copy2(source, into)


class OwnImports(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="own-imports-"))
        self.site = self.root / "app/lib/python3.14/site-packages"
        (self.site / "demo").mkdir(parents=True)
        (self.site / "demo/__init__.py").write_text("")
        (self.root / "runtime").mkdir()

    def check(self, files, host_only=None):
        for name, text in files.items():
            path = self.root / "app" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(textwrap.dedent(text))
        return verify.check_own(self.root / "app", self.root / "runtime", host_only)

    def missing(self, report):
        return [entry["import"] for entry in report["missing"]]

    def test_a_module_the_recipe_left_out_fails_at_top_level_and_in_a_method(self):
        report = self.check({
            "lib/python3.14/site-packages/demo/app.py": '''
                from .pages import Overview
                class App:
                    def pair(self):
                        from .qr import matrix
                        from . import overview
                '''})
        self.assertEqual(self.missing(report), ["demo.pages.Overview", "demo.qr.matrix", "demo.overview"])

    def test_shipped_modules_pass(self):
        report = self.check({
            "lib/python3.14/site-packages/demo/pages.py": "from . import overview as V\nfrom .overview import line\n",
            "lib/python3.14/site-packages/demo/overview.py": "def line(): pass\n",
            "lib/python3.14/site-packages/demo/app.py": "from .pages import V\nimport demo.overview\n",
        })
        self.assertEqual((self.missing(report), report["checked"]), ([], 4))

    def test_the_launcher_in_bin_is_checked(self):
        report = self.check({"bin/demo-real": "#!/usr/bin/python3 -s\nfrom demo.application import main\n"})
        self.assertEqual(self.missing(report), ["demo.application.main"])

    def test_a_guarded_or_host_only_import_is_not_required(self):
        report = self.check({
            "lib/python3.14/site-packages/demo/app.py": '''
                try:
                    from .qr import matrix
                except ImportError:
                    matrix = None
                def host():
                    from .daemon import Daemon
                '''}, host_only={"demo.daemon": "host side only"})
        self.assertEqual(self.missing(report), [])

    def test_other_packages_are_the_runtime_check_s_business(self):
        report = self.check({"lib/python3.14/site-packages/demo/app.py": "from prairie_apps.qr_code import matrix\n"})
        self.assertEqual((self.missing(report), report["checked"]), ([], 0))

    def test_first_party_recipes_install_every_module_their_apps_import(self):
        runtime = self.root / "tree/lib/python3.14/site-packages"
        runtime.mkdir(parents=True)
        (runtime / "luma_appkit").symlink_to(ROOT / "src/luma-platform/appkit/luma_appkit")
        for manifest in sorted((ROOT / "packaging/flatpak/apps").glob("*/*.yml")):
            app = self.root / "apps" / manifest.parent.name
            app.mkdir(parents=True)
            install_recipe(manifest, app)
            report = verify.check_own(app, self.root / "tree", verify.host_only_modules(manifest.stem))
            self.assertEqual(self.missing(report), [], manifest.name)


if __name__ == "__main__":
    unittest.main()
