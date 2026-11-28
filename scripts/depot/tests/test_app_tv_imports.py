"""build-app.sh imports every bundled TV module on the runtime it builds against."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / 'scripts/depot/app-tv-imports.py'


class AppTvImports(unittest.TestCase):
    def run_on(self, files, tv=True):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp, 'lib/python3.14/site-packages')
            for name, text in files.items():
                path = site / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
            entry = Path(tmp, 'share/applications/org.example.App.desktop')
            entry.parent.mkdir(parents=True)
            entry.write_text('[Desktop Entry]\nType=Application\nName=App\n' + ('X-Luma-TV=true\n' if tv else ''))
            return subprocess.run([sys.executable, '-B', '-c', SCRIPT.read_text(), tmp],
                                  capture_output=True, text=True)

    def test_tv_modules_import(self):
        r = self.run_on({'apps/__init__.py': '', 'apps/photos_tv.py': 'X = 1\n', 'apps/tv_facts.py': '',
                         'apps/photos.py': 'raise SystemExit(9)\n'})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('apps.photos_tv', r.stdout)
        self.assertIn('apps.tv_facts', r.stdout)
        self.assertNotIn('apps.photos\n', r.stdout)

    def test_missing_runtime_token_fails(self):
        kit = {'kit/__init__.py': '', 'kit/tokens.py': 'TV = {"layout": {}}\n'}
        r = self.run_on({**kit, 'apps/__init__.py': '',
                         'apps/photos_tv.py': 'from kit import tokens\nT = tokens.TV["photos"]\n'})
        self.assertEqual(r.returncode, 1)
        self.assertIn('apps.photos_tv (org.example.App.desktop) does not import', r.stderr)
        self.assertIn("KeyError: 'photos'", r.stderr)

    def test_only_tv_apps_are_checked(self):
        r = self.run_on({'apps/__init__.py': '', 'apps/photos_tv.py': 'raise KeyError("photos")\n'}, tv=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('not a TV app', r.stdout)

    def test_no_tv_modules(self):
        self.assertEqual(self.run_on({'apps/__init__.py': '', 'apps/clock.py': ''}).returncode, 0)

    def test_build_app_runs_it_on_the_built_app(self):
        text = (ROOT / 'scripts/depot/build-app.sh').read_text()
        self.assertIn('--run "$work/build" "$work/manifest.json"', text)
        self.assertIn('scripts/depot/app-tv-imports.py', text)


if __name__ == '__main__':
    unittest.main()
