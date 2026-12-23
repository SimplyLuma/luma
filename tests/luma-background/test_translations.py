# SPDX-License-Identifier: MPL-2.0
"""Every catalog explains each category in full and keeps the app's name."""

import gettext
import importlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import luma_background
from luma_background import categories

PO = Path(luma_background.__file__).resolve().parents[1] / "po"


def sentences():
    return [
        sentence
        for category in categories.CATEGORIES.values()
        for sentence in (category.explanation("Usage"), category.consequence("Usage"))
    ]


class Translations(unittest.TestCase):
    def tearDown(self):
        importlib.reload(categories)

    def test_each_language_explains_every_category(self):
        english = sentences()
        languages = [line for line in (PO / "LINGUAS").read_text().splitlines() if line[:1] != "#"]
        for language in languages:
            with self.subTest(language=language), tempfile.TemporaryDirectory() as root:
                messages = Path(root, language, "LC_MESSAGES")
                messages.mkdir(parents=True)
                subprocess.run(
                    ["msgfmt", "--check", "-o", messages / "luma-background.mo", PO / f"{language}.po"],
                    check=True,
                )
                with mock.patch.object(gettext, "_default_localedir", root), \
                        mock.patch.dict(os.environ, {"LANGUAGE": language}):
                    importlib.reload(categories)
                for before, after in zip(english, sentences(), strict=True):
                    self.assertNotEqual(before, after)
                    self.assertIn("Usage", after)


if __name__ == "__main__":
    unittest.main()
