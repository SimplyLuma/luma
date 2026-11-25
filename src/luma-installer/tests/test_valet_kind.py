# SPDX-License-Identifier: Apache-2.0
"""Valet's sheet for a package file without a launcher (valet_kind; design S4)."""
from __future__ import annotations

import os
import unittest

from luma_installer import classify as c, placement as p, valet_kind as k
from luma_installer.classify import PackageInfo

CONSOLE = p.Option(c.CONSOLE_APPLICATION, p.CONSOLE, "A console app", False)
MODULE = p.Option(c.SYSTEM_MODULE, p.SYSTEM, "A system module", True)
TOOL = p.Option(c.SYSTEM_TOOL, p.SYSTEM, "A system tool", True)
SERVICE = ("It also carries a service, smartd. In its sandbox the service stays off. "
           "You can install it as a system module with full control instead.")


def placed(options=(), default="", **extra):
    values = dict(package="smartmontools", family="rpm", kind=c.CHOICE, options=tuple(options), default=default,
                  ask=True, command="/usr/sbin/smartctl", chosen=default or (options[0].kind if options else ""))
    values.update(extra)
    return p.Placement(**values)


def refused(why, sentence="A reason.", **extra):
    return placed(unavailable=sentence, why=why, **extra)


def classified(name, *files, family="deb", **extra):
    info = PackageInfo(name, "1.0", family, files=tuple(files), **extra)
    result = c.classify(c.Request(info, arrival=c.FILE, release=p.DEFAULT_RELEASES[family], origin="file"))
    return p.decide(result, info, arrival=c.FILE)


class Headlines(unittest.TestCase):
    """S4.1: one card, three headlines chosen by why; Close is the only button."""

    def setUp(self):
        os.environ.pop(c.DATA_ENVIRONMENT, None)
        c.curated_list.cache_clear()

    def test_each_reason_has_its_headline_and_icon(self):
        expected = {
            "ubuntu-system": ("Can’t be installed yet", "clock"), "module-build": ("Can’t be installed yet", "clock"),
            "library": ("Can’t be installed yet", "clock"), "workspace": ("Can’t be installed yet", "clock"),
            "part": ("Can’t be installed yet", "clock"), "add-on": ("Can’t be installed yet", "clock"),
            "source": ("Can’t be installed yet", "clock"), "store-off": ("Can’t be installed yet", "clock"),
            "unknown": ("Can’t be installed yet", "clock"),
            "device-rules": ("Nothing to install", "info"), "has-it": ("Nothing to install", "info"),
            "image-has": ("Nothing to install", "info"),
            "refused": ("Can’t be installed on Luma", "ban"),
        }
        for why, (headline, icon) in expected.items():
            sheet = k.refusal(refused(why))
            self.assertEqual((sheet.state, sheet.headline, sheet.icon), ("no", headline, icon), why)
            self.assertEqual((sheet.primary, sheet.secondary, sheet.primary_on), ("Close", "", True), why)
            self.assertTrue(sheet.plain, why)
            self.assertEqual(sheet.choices, (), why)

    def test_the_engine_picks_the_case(self):
        cases = {
            ("smartmontools", ("/usr/sbin/smartctl", "/lib/systemd/system/smartmontools.service")): None,
            ("fonts-x", ("/usr/share/fonts/truetype/x/x.ttf",)): ("add-on", "Can’t be installed yet"),
            ("libfoo-dev", ("/usr/include/foo.h", "/usr/lib/x86_64-linux-gnu/libfoo.so")): ("library", "Can’t be installed yet"),
            ("android-sdk-platform-tools-common", ("/lib/udev/rules.d/51-android.rules",)): ("device-rules", "Nothing to install"),
        }
        for (name, files), want in cases.items():
            placement = classified(name, *files)
            if want is None:
                continue
            sheet = k.refusal(placement)
            self.assertEqual((placement.why, sheet.headline), want, name)

    def test_nothing_on_luma_was_changed_is_said_once(self):
        placement = classified("fonts-x", "/usr/share/fonts/truetype/x/x.ttf")
        self.assertEqual(placement.unavailable, "Fonts from package files can't be installed yet.")
        self.assertNotIn(k.UNCHANGED, k.refusal(placement).reason)

    def test_ubuntu_system_changes_offer_the_fedora_package(self):
        sheet = k.refusal(refused("ubuntu-system", family="deb"))
        self.assertEqual(sheet.alternative, "The Fedora package of smartmontools can be installed, with full control.")
        self.assertEqual(sheet.reason_phone, "System changes come only from Fedora packages for now.")
        self.assertEqual(sheet.alternative_phone, "Its Fedora package can be installed.")

    def test_luma_already_has_it_names_it_on_a_phone(self):
        sheet = k.refusal(refused("has-it", "Luma already has its own avahi-daemon, so this file isn't needed.",
                                  package="avahi-daemon"))
        self.assertEqual(sheet.reason, "Luma already has its own avahi-daemon, so this file isn’t needed.")
        self.assertEqual(sheet.reason_phone, "Luma already has avahi-daemon.")

    def test_a_refusal_is_a_sentence(self):
        self.assertEqual(p._sentence("snap-transitional package: never built"),
                         "Snap-transitional package: never built.")


class Asking(unittest.TestCase):
    """S4.2 and S4.3: sandboxed first and preselected without a chip; full control never preselected."""

    def test_the_sandboxed_option_comes_first_and_is_the_default(self):
        sheet = k.ask(placed((MODULE, CONSOLE), c.CONSOLE_APPLICATION, notice=SERVICE))
        self.assertEqual([choice.kind for choice in sheet.choices], [c.CONSOLE_APPLICATION, c.SYSTEM_MODULE])
        self.assertEqual((sheet.chosen, sheet.primary, sheet.primary_on), (c.CONSOLE_APPLICATION, "Install", True))
        self.assertEqual((sheet.title, sheet.em), ("How should it be installed?",
                                                   "Luma hasn’t reviewed this package, so you choose"))
        self.assertFalse(sheet.full_control)
        self.assertTrue(sheet.never)
        self.assertEqual(sheet.consequences, ())
        self.assertEqual(sheet.choices[0].detail, "Its own sandbox. smartctl is ready in Terminal.")
        self.assertEqual(sheet.choices[0].detail_phone, "Its own sandbox · smartctl in Terminal")

    def test_full_control_is_never_preselected_even_when_asked_for_as_default(self):
        sheet = k.ask(placed((CONSOLE, MODULE), c.SYSTEM_MODULE))  # a full-control default is not shown chosen
        self.assertEqual((sheet.chosen, sheet.primary_on), ("", False))
        sheet = k.ask(placed((CONSOLE, MODULE), c.CONSOLE_APPLICATION))
        self.assertEqual(sheet.chosen, c.CONSOLE_APPLICATION)
        self.assertEqual(p.harmful(placed((CONSOLE, MODULE), c.CONSOLE_APPLICATION)), [])

    def test_choosing_full_control_shows_the_tag_the_box_and_the_button(self):
        sheet = k.ask(placed((CONSOLE, MODULE), c.CONSOLE_APPLICATION, notice=SERVICE), chosen=c.SYSTEM_MODULE)
        self.assertTrue(sheet.full_control)
        self.assertEqual((sheet.primary, sheet.primary_on), ("Install with full control…", True))
        self.assertFalse(sheet.never)
        self.assertEqual(sheet.notice, "")
        self.assertEqual(sheet.consequences, (
            "With full control, smartmontools can", "change any file on this computer, including Luma’s own",
            "run its install scripts and its service as the system, with no sandbox"))
        self.assertTrue(sheet.after.startswith("It stays through updates and can be rolled back. If it can’t"))
        self.assertEqual(sheet.after_phone, "It stays through updates and can be rolled back.")

    def test_only_full_control_starts_unselected_with_the_button_dimmed(self):
        only = placed((TOOL,), "", package="ethtool", command="/usr/sbin/ethtool", words="System tool")
        sheet = k.ask(only)
        self.assertEqual((sheet.chosen, sheet.primary_on, sheet.full_control), ("", False, False))
        self.assertEqual(sheet.primary, "Install with full control…")
        self.assertEqual((sheet.title, sheet.em), ("How it installs", "Only with full control: it needs root to work"))
        self.assertEqual((sheet.consequences, sheet.never), ((), False))
        tapped = k.ask(only, chosen=c.SYSTEM_TOOL)
        self.assertEqual((tapped.chosen, tapped.primary_on, tapped.full_control), (c.SYSTEM_TOOL, True, True))
        self.assertEqual(tapped.consequences[2], "run its install scripts as the system, with no sandbox")
        self.assertEqual(tapped.kind_line(), "System tool · Fedora package")
        self.assertEqual(tapped.kind_line(phone=True), "System tool")

    def test_an_answer_that_is_not_offered_selects_nothing(self):
        self.assertEqual(k.ask(placed((CONSOLE,), c.CONSOLE_APPLICATION), chosen=c.SYSTEM_TOOL).chosen, "")


class Notices(unittest.TestCase):
    def test_the_way_round_is_dropped_when_it_is_on_the_sheet(self):
        sheet = k.ask(placed((CONSOLE, MODULE), c.CONSOLE_APPLICATION, notice=SERVICE))
        self.assertEqual(sheet.notice, "It also carries a service, smartd. In its sandbox the service stays off.")

    def test_the_way_round_is_kept_when_it_is_not(self):
        notice = ("It also carries a service, smartd. In its sandbox the service stays off. "
                  "Running it needs a system module, which Luma can't install for Ubuntu yet.")
        sheet = k.ask(placed((CONSOLE,), c.CONSOLE_APPLICATION, family="deb", notice=notice))
        self.assertEqual(sheet.notice, notice.replace("'", "’"))

    def test_the_engine_names_the_service(self):
        placement = classified("smartmontools", "/usr/sbin/smartctl", "/usr/lib/systemd/system/smartd.service",
                               family="rpm")
        if placement.notice:
            self.assertIn("It also carries a service, smartd.", placement.notice)
            self.assertEqual(placement.carries, "service")


class Done(unittest.TestCase):
    def test_done_shows_the_command(self):
        placement = placed((CONSOLE,), c.CONSOLE_APPLICATION, package="ripgrep", family="deb",
                           command="/usr/bin/rg", more=2)
        sheet = k.done(placement, "ripgrep_14.1.0-1_amd64.deb", "rg")
        self.assertEqual((sheet.state, sheet.command, sheet.more, sheet.words), ("done", "rg", 2, "Console app"))
        self.assertEqual((sheet.primary, sheet.primary_icon, sheet.secondary), ("Open Terminal", "square-terminal", "Done"))
        self.assertEqual(sheet.kind_line(), "Console app · Debian package")

    def test_more_counts_the_other_commands(self):
        placement = classified("ripgrep", "/usr/bin/rg", "/usr/bin/rg-helper", "/usr/share/man/man1/rg.1.gz")
        self.assertEqual((placement.command, placement.more), ("/usr/bin/rg", 1))

    def test_done_says_where_the_command_is(self):
        sheet = k.done(placed((CONSOLE,), c.CONSOLE_APPLICATION, command="/usr/bin/rg"), "", "rg")
        self.assertEqual((sheet.status, sheet.after, sheet.after_phone), (k.DONE_TITLE, k.DONE_AFTER, k.DONE_AFTER_PHONE))


class OneRoute(unittest.TestCase):
    """S4.5 1: one sandboxed route is said in a line, never a lone preselected card."""

    def test_one_sandboxed_route_is_a_line_and_install_confirms(self):
        sheet = k.ask(placed((CONSOLE,), c.CONSOLE_APPLICATION, family="deb", command="/usr/bin/rg", ask=False))
        self.assertTrue(sheet.single)
        self.assertEqual((sheet.title, sheet.em, sheet.primary, sheet.primary_on, sheet.never),
                         ("How it runs", "", "Install", True, True))

    def test_two_routes_keep_the_cards(self):
        self.assertFalse(k.ask(placed((CONSOLE, MODULE), c.CONSOLE_APPLICATION)).single)
        self.assertFalse(k.ask(placed((TOOL,), "")).single)


class DoneFull(unittest.TestCase):
    """S4.5 2: done after full control keeps the tag; never "Ready in Applications"."""

    def test_live_with_a_command(self):
        placement = placed((TOOL,), "", package="ethtool", command="/usr/sbin/ethtool", chosen=c.SYSTEM_TOOL,
                           words="System tool")
        sheet = k.done_full(placement, "ethtool-6.10-1.fc41.x86_64.rpm")
        self.assertTrue(sheet.full_control)
        self.assertEqual((sheet.status, sheet.command, sheet.service, sheet.primary, sheet.secondary),
                         ("Added with full control", "ethtool", "", "Open Terminal", "Done"))
        self.assertEqual(sheet.after, k.DONE_FULL_AFTER)

    def test_live_service_without_a_command(self):
        placement = placed((MODULE,), "", command="", chosen=c.SYSTEM_MODULE, unit="smartd")
        sheet = k.done_full(placement)
        self.assertEqual((sheet.service, sheet.service_state, sheet.command, sheet.primary, sheet.after),
                         ("smartd", "Its service · running", "", "Details", ""))

    def test_restart_shows_the_service_and_restart_now(self):
        placement = placed((CONSOLE, MODULE), c.CONSOLE_APPLICATION, chosen=c.SYSTEM_MODULE, unit="smartd",
                           words="Command-line tool with a service")
        sheet = k.done_full(placement, restart=True)
        self.assertEqual((sheet.status, sheet.waits, sheet.service, sheet.service_state_phone),
                         ("Added. It starts after a restart", True, "smartd", "Starts after a restart"))
        self.assertEqual((sheet.primary, sheet.primary_icon, sheet.secondary), ("Restart now…", "rotate-ccw", "Later"))
        self.assertEqual(sheet.kind_line(phone=True), "Command-line tool")
        self.assertEqual(sheet.kind_line(), "Command-line tool with a service · Fedora package")

    def test_restart_for_a_tool_shows_its_command(self):
        placement = placed((TOOL,), "", package="ethtool", command="/usr/sbin/ethtool", chosen=c.SYSTEM_TOOL)
        sheet = k.done_full(placement, restart=True)
        self.assertEqual((sheet.command, sheet.service), ("ethtool", ""))

    def test_the_engine_names_the_unit(self):
        placement = classified("smartmontools", "/usr/sbin/smartctl", "/usr/lib/systemd/system/smartd.service",
                               family="rpm")
        self.assertEqual(placement.unit, "smartd")


class PartWords(unittest.TestCase):
    def test_a_part_of_an_unknown_app(self):
        why, subject, sentence = p._not_yet(c.APPLICATION, "deb", c.Classification(c.APPLICATION, ()), c.FILE)
        self.assertEqual((why, sentence), ("part", "It's a part of another app, and Luma can't add parts to apps yet."))


if __name__ == "__main__":
    unittest.main()
