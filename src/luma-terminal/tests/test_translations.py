"""Each catalog reaches the person: a fresh Terminal names the home folder in its language."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


APP = Path(__file__).resolve().parents[1]
SAY = """
import gettext, sys
gettext._default_localedir = sys.argv[1]
from luma_terminal.model import TerminalModel
sys.stdout.buffer.write(TerminalModel("/home/nick", home="/home/nick").current.display_name.encode())
"""


class Translations(unittest.TestCase):
    def test_the_home_folder_is_in_the_sessions_language(self):
        for catalog in sorted((APP / "po").glob("*.po")):
            with self.subTest(catalog.stem), tempfile.TemporaryDirectory() as locale:
                messages = Path(locale, catalog.stem, "LC_MESSAGES")
                messages.mkdir(parents=True)
                subprocess.run(["msgfmt", "--check", "-o", messages / "luma-terminal.mo", catalog], check=True)
                said = subprocess.run([sys.executable, "-c", SAY, locale], cwd=APP, check=True, capture_output=True,
                                      env={**os.environ, "LANGUAGE": catalog.stem, "PYTHONDONTWRITEBYTECODE": "1"})
                self.assertNotIn(said.stdout.decode(), ("", "Home"))


if __name__ == "__main__":
    unittest.main()
