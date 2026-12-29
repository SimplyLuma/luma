# SPDX-License-Identifier: Apache-2.0
"""Who can send, in one set of words: Quick Options and Settings say the same, also in translation, both packages hold
their switch to luma-nearby-hand when they are built, and no screen offers a code that can't be typed anywhere."""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORDS = json.loads((ROOT / "src/luma-nearby-hand/data/who-can-send.json").read_text(encoding="utf-8"))
SHELL = (ROOT / "src/luma-shell-presentation/nearbyModel.js").read_text(encoding="utf-8")


def catalog(path):
    out = {}
    for block in (ROOT / path).read_text(encoding="utf-8").split("\n\n"):
        found = re.search(r'^msgid ((?:".*"\n)+)msgstr ((?:".*"\n?)+)', block, re.M)
        if found and "msgctxt" not in block:
            key, value = ("".join(re.findall(r'"(.*)"', part)) for part in found.groups())
            out[key] = value
    return out


def texts():
    def walk(value):
        for v in value.values() if isinstance(value, dict) else [value]:
            yield from ([v] if isinstance(v, str) else walk(v))
    return [t for key in ("heading", "choices", "ask", "notes") for t in walk(WORDS[key])]


class WhoCanSend(unittest.TestCase):
    def test_quick_options_has_every_text(self):
        for text in texts():
            with self.subTest(text=text):
                self.assertIn(f"_('{text}')", SHELL)

    def test_the_same_in_polish_and_there_in_portuguese(self):
        shell, settings = (catalog(f"patches/{name}/po/pl.po") for name in ("gnome-shell", "gnome-control-center"))
        portuguese = catalog("patches/gnome-shell/po/pt_BR.po")
        for text in texts():
            with self.subTest(text=text):
                self.assertTrue(shell.get(text))
                self.assertEqual(shell.get(text), settings.get(text))
                self.assertTrue(portuguese.get(text))

    def test_the_packages_hold_their_switch_to_the_service(self):
        for name in ("gnome-shell", "gnome-control-center"):
            with self.subTest(name=name):
                spec = (ROOT / f"patches/{name}/0000-luma-fedora-spec.patch").read_text(encoding="utf-8")
                self.assertRegex(spec, r"\n\+.*luma-nearby-hand/tests/who_can_send\.py")
                self.assertIn("luma-nearby-hand.tar.gz", spec)
                build = (ROOT / f"scripts/packages/build-{name}.sh").read_text(encoding="utf-8")
                self.assertIn("SOURCES/luma-nearby-hand.tar.gz", build)
        spec = (ROOT / "packaging/rpm/luma-nearby-hand.spec").read_text(encoding="utf-8")
        self.assertIn("tests/who_can_send.py -- gjs", spec)

    def test_no_code_is_offered(self):
        share = (ROOT / "src/luma-platform/appkit/luma_appkit/bar_nearby.py").read_text(encoding="utf-8")
        for source in (SHELL, share):
            for text in (*WORDS["nowhere"], "ShowCode", "EnterCode"):
                self.assertNotIn(text, source)
        self.assertNotIn("SetReach", share)  # who can send is chosen in two places, not three


if __name__ == "__main__":
    unittest.main()
