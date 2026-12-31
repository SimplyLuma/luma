# SPDX-License-Identifier: Apache-2.0
"""Parts of Luma a computer replaced on its own, and what that holds back.

Found on a tablet that followed nightly for weeks: desktop packages installed once
with ``rpm-ostree override replace`` stayed as old as the day they were installed,
every update succeeded, and nothing said so."""

import json
import unittest

import fakes
from fakes import graph_doc, release
from luma_update import cli
from luma_update.own_packages import own_packages, replacements_of

try:
    from luma_update.rpmostree import parse_deployment
except (ImportError, ValueError):  # no GObject introspection here
    parse_deployment = None


def package(name, evr, arch="x86_64"):
    """rpm-ostree's package tuple: [nevra, name, epoch, version, release, arch]."""
    epoch, _, rest = evr.rpartition(":")
    version, _, build = rest.partition("-")
    return (f"{name}-{evr}.{arch}", name, int(epoch or 0), version, build, arch)


def pair(name, yours, ours, arch="x86_64"):
    return package(name, yours, arch), package(name, ours, arch)


#: Desktop packages from an earlier build beside today's, a kernel this hardware needs and one the
#: person removed.
TABLET = {
    "base-local-replacements": [
        pair("mutter", "50.2-1.fc44.luma.40", "50.2-1.fc44.luma.61", "aarch64"),
        pair("mutter-common", "50.2-1.fc44.luma.40", "50.2-1.fc44.luma.61", "noarch"),
        pair("gnome-shell", "50.2-1.fc44.luma.380", "50.2-1.fc44.luma.9", "aarch64"),
        pair("gnome-control-center", "50.1-1.fc44.luma.9", "50.1-1.fc44.luma.10", "aarch64"),
        pair("kernel-core", "7.2.1-1.fc44", "7.2.4-1.fc44", "aarch64"),
    ],
    "requested-base-local-replacements": ["luma-tide-2-1.luma.15.fc44.noarch"],
    "base-removals": [package("kernel-modules-extra", "7.2.4-1.fc44", "aarch64")],
}


class Reading(unittest.TestCase):
    def names(self, values, device=()):
        return {item["name"]: item["order"] for item in own_packages(replacements_of(values), device)}

    def test_older_and_newer_are_told_apart_as_rpm_orders_them(self):
        self.assertEqual(self.names(TABLET), {"mutter": "older", "mutter-common": "older", "gnome-shell": "newer",
                                              "gnome-control-center": "older"})

    def test_the_kernel_and_drivers_are_never_offered_up(self):
        values = {"base-local-replacements": [pair(name, "1-1.fc44", "2-1.fc44") for name in (
            "kernel", "kernel-modules-core", "linux-firmware", "iwlwifi-mvm-firmware", "kmod-nvidia-7.2",
            "akmod-nvidia", "xorg-x11-drv-nvidia", "luma-fp6-platform", "microcode_ctl", "vim-minimal")]}
        self.assertEqual(self.names(values), {"vim-minimal": "older"})

    def test_a_device_repositorys_packages_are_the_hardwares(self):
        self.assertNotIn("mutter", self.names(TABLET, ("mutter", "mutter-common")))

    def test_an_inactive_request_and_removals_hold_nothing_back(self):
        self.assertNotIn("luma-tide", self.names(TABLET))
        self.assertEqual(replacements_of({"requested-base-local-replacements": ["a-1-1.noarch"],
                                          "base-removals": [package("vim", "1-1")]}), ())

    def test_replacements_from_a_repository(self):
        values = {"base-remote-replacements": {"updates": [pair("mesa", "26.1-1.fc44", "26.0-3.fc44")]}}
        self.assertEqual(self.names(values), {"mesa": "newer"})

    def test_who_built_it(self):
        built = {item["name"]: item["built_by"] for item in own_packages(replacements_of({
            "base-local-replacements": [pair("mutter", "50.2-1.fc44", "50.2-1.fc44.luma.61"),
                                        pair("luma-tide", "2-1.luma.3.fc44", "2-1.luma.4.fc44"),
                                        pair("gdm", "50-1.lumax.fc44", "50-1.fc44.luma.2")]}))}
        self.assertEqual(built, {"mutter": "other", "luma-tide": "luma", "gdm": "other"})

    def test_an_epoch_counts(self):
        self.assertEqual(self.names({"base-local-replacements": [pair("tool", "9-1", "1:2-1")]}), {"tool": "older"})

    def test_unreadable_records_are_left_out(self):
        for junk in (None, "mutter", [None], [[]], [["a", "b"]], [(("x",), ("y",))], {"repo": None}):
            self.assertEqual(replacements_of({"base-local-replacements": junk}), (), junk)

    @unittest.skipIf(parse_deployment is None, "PyGObject is not available")
    def test_the_deployment_carries_them(self):
        self.assertEqual(len(parse_deployment(TABLET).replacements), 5)


class Status(unittest.TestCase):
    def setUp(self):
        self.rig = fakes.Rig()
        self.addCleanup(self.rig.close)
        self.rig.publish(graph_doc([release("1.0.0", 1), release("1.0.1", 2)]))

    def test_published_read_from_the_next_start_and_said(self):
        backend = self.rig.backend
        backend.list[0].replacements = replacements_of(TABLET)
        engine = self.rig.engine()
        engine.refresh()
        own = engine.status().own_packages
        self.assertEqual([item["name"] for item in own if item["order"] == "older"],
                         ["gnome-control-center", "mutter", "mutter-common"])
        self.assertTrue(all(isinstance(value, str) for item in own for value in item.values()))
        published = json.loads(self.rig.paths.status_file.read_text())
        self.assertEqual(published["own_packages"], own)

        text = cli._human(published)
        self.assertIn("mutter-50.2-1.fc44.luma.40.aarch64  (Luma has mutter-50.2-1.fc44.luma.61.aarch64)", text)
        # Only the older ones, by name: --all would also bring back a kernel this computer removed.
        self.assertIn("rpm-ostree override reset gnome-control-center mutter mutter-common\n", text + "\n")
        self.assertNotIn("--all", text)
        self.assertIn("Your own version stays: gnome-shell", text)
        self.assertNotIn("Luma is up to date.", text)

    def test_nothing_replaced_says_nothing(self):
        engine = self.rig.engine()
        engine.refresh()
        self.assertEqual(engine.status().own_packages, [])
        text = cli._human(json.loads(self.rig.paths.status_file.read_text()))
        self.assertIn("Luma is up to date.", text)
        self.assertNotIn("your own", text.lower())


if __name__ == "__main__":
    unittest.main()
