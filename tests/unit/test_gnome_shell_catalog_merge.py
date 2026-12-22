# SPDX-License-Identifier: Apache-2.0
"""The spec's %prep merges Luma's shell catalogs into upstream's: upstream wins, but only where it translates."""
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC_PATCH = ROOT / "patches/gnome-shell/0000-luma-fedora-spec.patch"
CATALOGS = ROOT / "patches/gnome-shell/po"

UPSTREAM = '''msgid ""
msgstr ""
"Content-Type: text/plain; charset=UTF-8\\n"
"{plural}\\n"

msgid "Stop"
msgstr ""

#~ msgid "Accept"
#~ msgstr "Aceitar (old)"
'''


def prep_commands():
    """The gettext lines the spec patch adds, by language, with %{SOURCEn} named after its file."""
    text = SPEC_PATCH.read_text(encoding="utf-8")
    sources = dict(re.findall(r"^\+Source(\d+):\s+(luma-po-\S+\.po)$", text, re.M))
    lines = [re.sub(r"%\{SOURCE(\d+)\}", lambda m: sources[m.group(1)], line)
             for line in re.findall(r"^\+(msg\w+ .*po/\S+\.po.*)$", text, re.M)]
    return {lang: [line for line in lines if f"po/{lang}.po" in line]
            for lang in (re.fullmatch(r"luma-po-(.+)\.po", name).group(1) for name in sources.values())}


def translations(mo):
    text = subprocess.run(["msgunfmt", "--no-wrap", "-"], input=mo, check=True, capture_output=True).stdout.decode()
    return dict(re.findall(r'^msgid "(.*)"\nmsgstr "(.*)"$', text, re.M))


@unittest.skipUnless(shutil.which("msgcat") and shutil.which("msgfmt"), "gettext is not installed")
class CatalogMerge(unittest.TestCase):
    def test_obsolete_upstream_entries_do_not_shadow_luma_translations(self):
        commands = prep_commands()
        self.assertIn("pt_BR", commands)
        for lang, lines in commands.items():
            with self.subTest(lang=lang), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                (work / "po").mkdir()
                catalog = subprocess.run(["msgcat", "--no-wrap", CATALOGS / f"{lang}.po"], check=True,
                                         capture_output=True, text=True).stdout
                plural = re.search(r'^"(Plural-Forms: [^"]*?)(?:\\n)?"$', catalog, re.M).group(1)
                (work / f"po/{lang}.po").write_text(UPSTREAM.replace("{plural}", plural), encoding="utf-8")
                shutil.copy(CATALOGS / f"{lang}.po", work / f"luma-po-{lang}.po")
                for line in lines:
                    subprocess.run(shlex.split(line), cwd=work, check=True)
                compile_ = lambda path: subprocess.run(["msgfmt", "--check", "-o", "-", path], cwd=work,
                                                       check=True, capture_output=True).stdout
                luma = translations(compile_(f"luma-po-{lang}.po"))
                merged = translations(compile_(f"po/{lang}.po"))
                self.assertEqual({k: merged.get(k) for k in ("Accept", "Stop")},
                                 {k: luma[k] for k in ("Accept", "Stop")})


if __name__ == "__main__":
    unittest.main()
