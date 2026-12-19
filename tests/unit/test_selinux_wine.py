# SPDX-License-Identifier: Apache-2.0
"""Wine's WoW64 tree carries the label Fedora gives Wine's own tree.

Fedora's policy labels /usr/lib/wine/.+\\.so and /usr/lib/wine/.+-windows/
.+\\.(exe|dll|acm|drv|sys) textrel_shlib_t (the /usr/lib64 copies by path
equivalence). Fedora 44's Wine installs to /usr/lib64/wine-wow64 instead, so
its files are lib_t. Wine applies relocations to a 32-bit image's .text and
then makes it executable again; on Luma's /usr overlay (composefs, sysext)
SELinux refuses execmod on a lib_t file, so every 32-bit Windows program
failed to start (SimplyLuma/luma#611). luma_wine.cil gives the WoW64 tree the
same contexts.
"""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[2]
MODULE = ROOT / 'config/desktop/selinux/luma_wine.cil'
CONFIGURE = ROOT / 'image/luma-desktop/scripts/configure-system.sh'
FILECON = re.compile(r'\(filecon "([^"]+)" file \(system_u object_r (\w+) \(\(s0\) \(s0\)\)\)\)')


def contexts():
    text = '\n'.join(l for l in MODULE.read_text().splitlines() if not l.startswith(';'))
    return dict(FILECON.findall(text))


class WineLabels(unittest.TestCase):
    def test_image_compiles_the_module(self):
        call = re.search(r'^semodule -i (?:.*\\\n)*.*$', CONFIGURE.read_text(), re.M).group(0)
        self.assertIn('"$src/config/desktop/selinux/luma_wine.cil"', call)

    def test_wow64_tree_is_textrel_shlib_t(self):
        rules = contexts()
        self.assertEqual(rules, {
            r'/usr/lib/wine-wow64/.+\.so': 'textrel_shlib_t',
            r'/usr/lib/wine-wow64/.+-windows/.+\.(exe|dll|acm|drv|sys)': 'textrel_shlib_t',
        })

    def test_rules_match_the_files_that_failed(self):
        # /usr/lib64 resolves to /usr/lib through file_contexts.subs_dist
        paths = {
            'wine/i386-windows/ntdll.dll': True,
            'wine/i386-windows/kernel32.dll': True,
            'wine/x86_64-windows/ntdll.dll': True,
            'wine/x86_64-unix/ntdll.so': True,
            'wine/i386-windows/luma_relay.dll': True,
            'wine/i386-windows/ntdll.dll.txt': False,
        }
        rules = [re.compile(pattern) for pattern in contexts()]
        for tail, labelled in paths.items():
            path = '/usr/lib/wine-wow64/' + tail
            self.assertEqual(any(r.fullmatch(path) for r in rules), labelled, path)


if __name__ == '__main__':
    unittest.main()
