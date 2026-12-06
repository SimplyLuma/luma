"""System default applications live in one desktop-neutral list.

GNOME read luma-desktop-launcher-policy's /etc/xdg/gnome-mimeapps.list first
and prairie-core-apps' /etc/xdg/mimeapps.list after it; other desktops (KDE
Plasma) read only the second. Both are now one /etc/xdg/mimeapps.list that
every desktop reads: for every type, the launcher policy's applications come
first and prairie-core-apps' former ones follow, which is the order GIO tried
them in before, so GNOME resolves exactly as it did.
"""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
POLICY = ROOT / 'src/luma-desktop-launcher-policy'


def entries(path):
    out = {}
    for line in path.read_text(encoding='utf-8').splitlines():
        if not line or line.startswith(('#', '[')) or '=' not in line:
            continue
        key, value = line.split('=', 1)
        out[key] = [item for item in value.split(';') if item]
    return out


class DesktopNeutralDefaults(unittest.TestCase):
    def test_one_list_with_prairie_defaults_after_the_policy(self):
        merged = entries(POLICY / 'mimeapps.list')
        former = entries(ROOT / 'src/prairie-core/data/luma-mimeapps.list')
        for mime, apps in former.items():
            with self.subTest(type=mime):
                self.assertIn(mime, merged)
                tail = [app for app in merged[mime] if app in apps]
                self.assertEqual(tail, [app for app in apps if app in merged[mime]])

    def test_no_desktop_specific_or_second_system_list(self):
        self.assertFalse((POLICY / 'gnome-mimeapps.list').exists())
        launcher = (ROOT / 'packaging/rpm/luma-desktop-launcher-policy.spec').read_text()
        prairie = (ROOT / 'packaging/rpm/prairie-core-apps.spec').read_text()
        self.assertIn('%config(noreplace) %{_sysconfdir}/xdg/mimeapps.list', launcher)
        self.assertNotIn('gnome-mimeapps.list %{buildroot}', launcher)
        self.assertNotIn('%{_sysconfdir}/xdg/mimeapps.list', prairie)


if __name__ == '__main__':
    unittest.main()
