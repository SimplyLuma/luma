"""Each catalog reaches the person: a fresh Calculator says an error in its language."""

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
from luma_calc.engine import Calculator
calculator = Calculator(expression="1÷0")
calculator.press("=")
sys.stdout.buffer.write(calculator.error.encode())
"""


class Translations(unittest.TestCase):
    def test_an_error_is_in_the_sessions_language(self):
        for catalog in sorted((APP / "po").glob("*.po")):
            with self.subTest(catalog.stem), tempfile.TemporaryDirectory() as locale:
                messages = Path(locale, catalog.stem, "LC_MESSAGES")
                messages.mkdir(parents=True)
                subprocess.run(["msgfmt", "--check", "-o", messages / "luma-calculator.mo", catalog], check=True)
                said = subprocess.run([sys.executable, "-c", SAY, locale], cwd=APP, check=True, capture_output=True,
                                      env={**os.environ, "LANGUAGE": catalog.stem, "PYTHONDONTWRITEBYTECODE": "1"})
                self.assertNotIn(said.stdout.decode(), ("", "Can’t divide by 0"))


if __name__ == "__main__":
    unittest.main()
