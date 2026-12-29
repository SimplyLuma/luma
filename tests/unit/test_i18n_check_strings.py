# SPDX-License-Identifier: Apache-2.0
import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

SOURCE = '''
"""Module docstring is not UI."""
import logging
log = logging.getLogger("x")
__all__ = ("Setup", "Zone")
HEAD = N_("Set up this Luma")

def page(ssid):
    log.info("Joined the network %s", ssid)
    if ssid == "Other network":
        raise ValueError("Bad network name")
    label(_("Time zone"))
    label("Choose a photo")
    button("Done", css_classes=["su-bt"])
    label("Luma")  # i18n: ignore
    return {"Title key": 1}, _("Password for {network}").format(network=ssid)
'''

PATCH = """--- a/js/ui/panel.js
+++ b/js/ui/panel.js
@@ -1,3 +1,5 @@
 const keep = 'Context line';
+const label = new St.Label({text: _('Quick Options')});
+button.set_label('Open Depot');
+log('Panel rebuilt');
--- a/src/shell-app.c
+++ b/src/shell-app.c
@@ -1 +1,2 @@
+g_message ("Not JavaScript");
"""

C_SOURCE = '''
#include "cc-luma-rows.h"
/* "Not text" */
static const char *names[] = { N_("All apps"), "Free windows" };
static void render (View *v, gint64 count)
{
  g_warning ("Could not draw the page: %s", "Broken page");
  gtk_widget_add_css_class (v->root, "Title Box");
  cf_sw (v, card, "hot", _("Hot corner"),
         _("Point at the top left corner "
           "to see all windows"));
  switch_row (v, card, "edges", "Screen edges", g_str_equal (key, "Some key") ? _("On") : "Drag a \\"window\\"");
  g_strdup_printf ("%" G_GINT64_FORMAT " workspaces", count);
  g_strdup_printf (ngettext ("%d display", "%d displays", count), (int) count);
  cf_text ("Prairie Dog", "cf-out"); /* i18n: ignore */
}
'''

SERIES = ("""--- /dev/null
+++ b/shell/cc-luma-page.c
@@ -0,0 +1,6 @@
+void page (void)
+{
+  row ("Hot corner");
+  row ("Screen edges",
+       "Drag a window");
+}
--- /dev/null
+++ b/shell/test-luma-page.c
@@ -0,0 +1 @@
+row ("Only in a test");
""", """--- a/shell/cc-luma-page.c
+++ b/shell/cc-luma-page.c
@@ -1,6 +1,6 @@
 void page (void)
 {
-  row ("Hot corner");
+  row (_("Hot corner"));
   row ("Screen edges",
        "Drag a window");
 }
""")


class CheckStrings(unittest.TestCase):
    def test_human_text(self):
        for text in ("Done", "Choose a photo", "Password for {network}", "Weak. Try 8 or more characters."):
            self.assertTrue(check.looks_human(text), text)
        for text in ("su-bt", "org.projectluma.Setup", "/usr/share", "LANG", "startup: style", "x", "en_US.UTF-8"):
            self.assertFalse(check.looks_human(text), text)

    def test_python_marked_and_unmarked(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "page.py"
            path.write_text(SOURCE, encoding="utf-8")
            found = check.python_strings(path)
        unmarked = sorted(text for _line, text, marked in found if not marked)
        marked = sorted(text for _line, text, marked in found if marked)
        self.assertEqual(unmarked, ["Choose a photo", "Done"])
        self.assertEqual(marked, ["Password for {network}", "Set up this Luma", "Time zone"])

    def test_python_fstring_is_read_whole(self):
        source = ('def page(n, account):\n'
                  '    label(f"{n} app{\'s\' if n != 1 else \'\'}")\n'
                  '    label(f"@{account}")\n'
                  '    log.info(f"{n} apps chosen")\n')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "page.py"
            path.write_text(source, encoding="utf-8")
            found = check.python_strings(path)
        self.assertEqual([(line, marked) for line, _text, marked in found], [(2, False)])

    def test_patch_added_js_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "0001-x.patch"
            path.write_text(PATCH, encoding="utf-8")
            found = check.patch_strings(path)
        self.assertEqual(sorted((text, marked) for _line, text, marked in found),
                         [("Open Depot", False), ("Quick Options", True)])

    def test_numeric_property_name_is_not_a_label(self):
        found = check.c_strings('prop_double (display, "Energy"); gtk_label_new ("Energy");')
        self.assertEqual([(text, marked) for _, _, text, marked in found], [("Energy", False)])

    def test_c_strings(self):
        found = check.c_strings(C_SOURCE)
        self.assertEqual([text for _f, _l, text, marked in found if marked],
                         ["All apps", "Hot corner", "Point at the top left corner to see all windows",
                          "%d display", "%d displays"])
        self.assertEqual([text for _f, _l, text, marked in found if not marked],
                         ["Free windows", "Screen edges", 'Drag a "window"', "%d workspaces"])

    def series(self, tmp, count):
        paths = [Path(tmp) / f"000{n}-page.patch" for n in range(1, count + 1)]
        for path, text in zip(paths, SERIES):
            path.write_text(text, encoding="utf-8")
        return [(path.name, line, target, text, marked)
                for path, line, target, text, marked in check.series_c_strings(paths)]

    def test_series_reads_what_the_last_patch_leaves(self):
        page = "shell/cc-luma-page.c"
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.series(tmp, 1), [("0001-page.patch", 6, page, "Hot corner", False),
                                                   ("0001-page.patch", 7, page, "Screen edges", False),
                                                   ("0001-page.patch", 8, page, "Drag a window", False)])
            self.assertEqual(self.series(tmp, 2), [("0001-page.patch", 7, page, "Screen edges", False),
                                                   ("0001-page.patch", 8, page, "Drag a window", False),
                                                   ("0002-page.patch", 7, page, "Hot corner", True)])

    def test_unconverted_files_only_leave_the_list(self):
        component = {"domain": "x", "sources": ["patches/x/0*.patch"], "baseline": "po/unmarked.txt"}
        root = check.ROOT
        with tempfile.TemporaryDirectory() as tmp:
            try:
                check.ROOT = Path(tmp)
                (check.ROOT / "patches/x").mkdir(parents=True)
                self.series(check.ROOT / "patches/x", 2)
                self.assertEqual({text for _f, _l, text in check.scan(component)[0]}, {"Screen edges", "Drag a window"})
                component["unconverted"] = ["shell/cc-luma-page.c", "shell/cc-luma-done.c"]
                self.assertEqual(check.scan(component)[0], [])
                self.assertEqual(component["_waiting"], {"shell/cc-luma-page.c"})
                self.assertEqual(component["_converted"], ["shell/cc-luma-done.c"])
            finally:
                check.ROOT = root

    def test_code_between_literals_is_not_text(self):
        for text in ("), position: 0.5, islands: [", " ? weather.value : ", ").filter(Boolean).pop() ?? "):
            self.assertFalse(check.looks_human(text), text)

    def test_listed_components_pass(self):
        self.assertEqual(check.main([]), 0)


if __name__ == "__main__":
    unittest.main()
