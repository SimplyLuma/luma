"""An app may import only the luma_appkit names its published runtime has."""
import importlib.util
from pathlib import Path
import tempfile
import textwrap
import unittest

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


if __name__ == "__main__":
    unittest.main()
