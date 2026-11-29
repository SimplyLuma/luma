# SPDX-License-Identifier: Apache-2.0
"""Luma user units the first-boot setup session needs stay exempt from the person-session drop-in.

luma-shell-state installs a prefix drop-in (luma-.service.d/10-luma-person-session.conf)
that skips Luma user units for system accounts and for GDM's greeter and
initial-setup users. A unit replaces it with a same-named drop-in in a more
specific directory. GDM's first-boot setup session (gnome-initial-setup group)
needs luma-setup and Luma Cast (ADR-034; gate stage no-account-cast), including
the Cast backends that find screens. 20261129 shipped Cast skipped there.
"""
from pathlib import Path
import re
import unittest

REPO = Path(__file__).resolve().parents[2]
NAME = '10-luma-person-session.conf'
SHELL_STATE_SPEC = REPO / 'packaging/rpm/luma-shell-state.spec'
SHELL_STATE_CONF = REPO / 'src/luma-shell-state/luma-person-session.conf'
SETUP_SPEC = REPO / 'packaging/rpm/luma-setup.spec'
CAST_CONF = REPO / 'src/luma-cast/data/systemd' / NAME
CAST_MESON = REPO / 'src/luma-cast/meson.build'


def lines(path):
    return [line.strip() for line in path.read_text().splitlines() if line.strip() and not line.startswith('#')]


class PersonSessionExemptions(unittest.TestCase):
    def test_shared_drop_in_name_and_conditions(self):
        self.assertIn(f'luma-.service.d/{NAME}', SHELL_STATE_SPEC.read_text())
        self.assertIn('ConditionGroup=!gnome-initial-setup', lines(SHELL_STATE_CONF))
        self.assertIn('ConditionGroup=!gdm', lines(SHELL_STATE_CONF))

    def test_setup_masks_it(self):
        self.assertIn(f'ln -s /dev/null %{{buildroot}}%{{_userunitdir}}/luma-setup.service.d/{NAME}',
                      SETUP_SPEC.read_text())

    def test_cast_runs_in_first_boot_setup_not_the_greeter(self):
        conf = lines(CAST_CONF)
        self.assertIn('ConditionUser=!@system', conf)
        self.assertIn('ConditionGroup=!gdm', conf)
        self.assertFalse([line for line in conf if 'gnome-initial-setup' in line])
        meson = CAST_MESON.read_text()
        self.assertIn(f"install_data('data/systemd/{NAME}', install_dir: userunitdir / 'luma-cast.service.d')", meson)
        self.assertRegex(meson, re.escape(f"install_symlink('{NAME}', install_dir: userunitdir / 'luma-cast-.service.d'")
                         + r"\s*,?\s*pointing_to: '\.\./luma-cast\.service\.d/" + re.escape(NAME) + "'")

    def test_every_cast_user_unit_is_covered(self):
        # luma-cast-.service.d covers a unit only when its name starts with luma-cast-.
        units = sorted(p.name.removesuffix('.in') for p in (REPO / 'src/luma-cast').rglob('*.service*')
                       if p.name.endswith(('.service', '.service.in')) and '[Service]' in p.read_text())
        self.assertIn('luma-cast.service', units)
        for unit in units:
            self.assertTrue(unit == 'luma-cast.service' or unit.startswith('luma-cast-'), unit)


if __name__ == '__main__':
    unittest.main()
