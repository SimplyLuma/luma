# SPDX-License-Identifier: Apache-2.0
"""A toast in Settings is a plain, translated sentence: no error's own text, no message for developers."""
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
PAGES = ("shell/cc-luma-*.c", "shell/luma-activation-code.c", "shell/luma-qr-scanner.c")
TOAST = re.compile(r"\b(luma_toast_show(?:_with_undo|_busy)?|luma_toast_new|toast) \((.*)")
# Drawn from the design's sample data only: a live page has another row there, or none.
SAMPLE = {"Choose files, then a device", "%s is connected", "Device restored", "Device forgotten", "Opens %s sign-in",
          "Opens screen reader settings", "Looking for printers on Studio North…", "Test page sent to %s", "Opens %s",
          "Signed out", "Choose a picture", "Opens Parental Controls", "Priya sets a new password when she next signs in",
          "Pick a date and time", "Opens Depot", "System details copied"}
# Translated, but they name a key or a fault in the call: the page's own sentence is said instead.
NOT_SAID = re.compile(r"%s|^Invalid |^Unknown |invalid|is locked$|^(Volume|Balance) out of range$|can’t take that|did not remain saved$|"
                      r"^At least one valid|^Mute is on or off$|^Choose On or Off$|^Enter a text value$|^Settings has closed$|"
                      r"^Bluetooth Settings has closed$|has no owner yet$|has no such configuration$|^NetworkManager isn’t|"
                      r"service has restarted$|permission service isn’t available$|connection timed out$|needs a visible Settings window$|"
                      r"^Search indexer location settings|does not expose a separate cache$|^Accounts aren’t available$|"
                      r"^Printers aren’t connected$|^The desktop is not running$|no longer has a permission entry$|"
                      r"^Formats are locked$|^Choose an available hotspot band$|^Couldn’t save the folder$")


class SettingsToasts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tree:
            subprocess.run(["git", "init", "-q", tree], check=True)
            for patch in sorted(PATCHES.glob("0[0-9][0-9][0-9]-*.patch")):
                if "+++ b/shell/cc-luma-" in patch.read_text(encoding="utf-8", errors="replace"):
                    subprocess.run(["git", "apply", "-p1", *(f"--include={page}" for page in PAGES), str(patch)], cwd=tree, check=True)
            cls.pages = {page.name: page.read_text(encoding="utf-8") for page in sorted(p for name in PAGES for p in Path(tree).glob(name))}
        cls.said = cls.pages["cc-luma-said.c"]
        cls.toasts = [(name, call, line) for name, text in cls.pages.items() for line in text.splitlines()
                      if not line.startswith("static") for _function, call in TOAST.findall(line)]

    def test_no_error_text_reaches_a_toast(self):
        self.assertGreater(len(self.toasts), 40)
        self.assertEqual([(name, call) for name, call, _line in self.toasts
                          if re.search(r"(error|failure|reason|problem|why)\w*->message|get_error|strerror", call)], [])
        # In GNOME's panels, which this has only the patches of: what was added is taken out again.
        added = {}
        for patch in sorted(PATCHES.glob("0[0-9][0-9][0-9]-*.patch")):
            for line in patch.read_text(encoding="utf-8", errors="replace").splitlines():
                if line[:1] in "+-" and re.search(r"toast_(show|new)\w* \(.*error->message", line):
                    added[line[1:].strip()] = added.get(line[1:].strip(), 0) + (1 if line[0] == "+" else -1)
        self.assertEqual([line for line, count in added.items() if count > 0], [])

    def test_no_toast_for_developers(self):
        """Each literal is translated; one marked for developers is never said, but in the sample pages."""
        for name, call, line in self.toasts:
            for start, literal in re.findall(r'(_\(|C_\("[^"]*", |^|[ (])"((?:[^"\\]|\\.)*)"', call):
                if start.startswith(("_(", "C_(")) or re.fullmatch(r"[a-z-]*", literal):
                    continue
                with self.subTest(page=name, text=literal):
                    self.assertIn("i18n: ignore", line)
                    self.assertIn(literal, SAMPLE)

    def test_only_one_way_from_an_error_to_a_toast(self):
        self.assertIn("cc_luma_say_error (v->root, v->page, v->image_error);", self.pages["cc-luma-view.c"])
        self.assertEqual(self.said.count("luma_toast_show ("), 1)
        self.assertNotIn("g_error_copy", self.said)

    def test_every_sentence_for_a_person_is_listed(self):
        """An error with a translated text is either listed in cc-luma-said.c or known not to be one."""
        listed = set(re.findall(r'^  N_\("(.*)"\),$', self.said, re.M))
        raised, others = set(), ""
        for name, text in self.pages.items():
            if name == "cc-luma-said.c":
                continue
            others += text
            for call in re.findall(r"\b(?:g_set_error(?:_literal)?|g_error_new(?:_literal)?|fail|refuse) \((.*?)\);", text, re.S):
                raised |= set(re.findall(r'(?<![A-Z])_\("([^"]*)"\)', call))
        self.assertGreater(len(raised), 100)
        self.assertEqual(sorted(text for text in raised - listed if not NOT_SAID.search(text)), [])
        self.assertEqual(sorted(text for text in listed if f'"{text}"' not in others), [])
        self.assertEqual(sorted(text for text in listed if NOT_SAID.search(text)), [])

    def test_navigation_has_one_owner(self):
        shell, view = self.pages["cc-luma-shell.c"], self.pages["cc-luma-view.c"]
        router = shell[shell.index("view_route (GtkWidget *view"):]
        self.assertIn("  cc_luma_shell_go (data, page);\n  return TRUE;", router[:router.index("\n}")])
        go = view[view.index("static gboolean draw_page"):view.index("static void navigate (")]
        self.assertNotIn("report_error", go)
        self.assertNotIn("toast", go.replace("never a toast", ""))


if __name__ == "__main__":
    unittest.main()
