# SPDX-License-Identifier: Apache-2.0
"""Luma's seal and "Verified" follow what the signed catalogue proves, never the developer's name."""
from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(HERE.parent), str(ROOT / "src/luma-platform/appkit"), str(ROOT / "src/luma-installer")]

from luma_depot import channels  # noqa: E402
from luma_depot.model import catalogue_v1, rules  # noqa: E402
from luma_depot.model.live import world_from  # noqa: E402
from luma_depot.model.world import PACKAGE_WORDS, Look, seal_of  # noqa: E402
from luma_depot.names import reads_as_luma  # noqa: E402
from luma_depot.providers import App, Catalogue, InstalledApp  # noqa: E402

OWN_ID = "org.projectluma.Depot"
LUMA = {"id": "luma", "name": "Project Luma", "verified": True}
#: The names our own listings carry today: none of them is what earns the seal.
OURS = ("Project Luma", "Simply Luma", "Luma", "Example Browser LLC", "someone")
#: Names that say Luma, in the ways a form takes them.
SAYS_LUMA = ("Luma", "LUMA", " luma ", "L u m a", "Luma ✓", "Luma™", "Lumа", "Ⅼuma", "Ｌｕｍａ", "Lurna", "1uma",
             "Lu​ma", "Simply Luma", "Simply-Luma", "Project Luma", "The Luma Team", "Luma, Inc.", "Lüma", "𝐋𝐮𝐦𝐚",
             "Luma Luma", "Luma (Official)", "‮Luma")
OTHER_NAMES = ("Luma Labs", "Lumapps", "Illuma", "Lumafusion", "Lum", "Example", "", "Bluma", "Alum Apps")


def app(app_id="org.example.Paint", developer=None, **changes) -> dict:
    return {"id": app_id, "kind": "app", "name": "Paint", "summary": "Draw", "cat": "create", "format": "flatpak",
            "developer": developer or {"id": "dev_example", "name": "Example", "verified": True}, "first_party": False,
            "runs": ["desktop", "phone", "tv"], "updated": "2026-12-01", "version": "1.0", **changes}


def named(name, verified=True, **changes) -> dict:
    return app(developer={"id": "dev_example", "name": name, "verified": verified}, **changes)


def world(*entries, installed=(), catalogue=None):
    document = {"apps": list(entries)}
    return world_from(catalogue, {i: InstalledApp(i, "1.0", 0) for i in installed},
                      listings=catalogue_v1.parse(document), curated=catalogue_v1.curated(document))


class TheSeal(unittest.TestCase):
    def test_our_own_apps_have_it_whatever_name_they_carry(self) -> None:
        for name in OURS:
            made = world(app("org.projectluma.Notes", dict(LUMA, name=name), first_party=True))
            item = made.item("app", "org.projectluma.Notes")
            self.assertEqual((item.seal, item.app.tier, PACKAGE_WORDS[item.app.package_kind]),
                             ("luma", "luma", "Luma app"), name)

    def test_a_developers_name_never_earns_it(self) -> None:
        for name in SAYS_LUMA:
            item = world(named(name)).item("app", "org.example.Paint")
            self.assertEqual((item.seal, item.app.tier, item.app.package_kind, item.app.developer_verified),
                             ("community", "listed", "flatpak", ""), name)

    def test_half_a_proof_is_none(self) -> None:
        for entry in (app(developer=LUMA), app(first_party=True), app(first_party="true", developer=LUMA),
                      app(first_party=1, developer=LUMA), {k: v for k, v in app(first_party=True, dev="Luma").items()
                                                           if k != "developer"}):
            self.assertNotEqual(catalogue_v1.seal_of_entry(entry), "luma")
            self.assertNotEqual(world(entry).item("app", "org.example.Paint").seal, "luma")

    def test_verified_is_the_catalogues_word(self) -> None:
        self.assertEqual(world(named("Example")).item("app", "org.example.Paint").seal, "verified")
        self.assertEqual(world(named("Example", False)).item("app", "org.example.Paint").seal, "community")
        self.assertEqual(world(named("Verified", False)).item("app", "org.example.Paint").seal, "community")
        self.assertEqual(world(named("Luma Labs")).item("app", "org.example.Paint").seal, "verified")

    def test_a_listings_own_details_cant_say_who_made_it(self) -> None:
        claim = {"first_party": True, "developer": LUMA, "verified": True, "id": "org.projectluma.Notes", "kind": "app",
                 "line": "A theme", "type": "Theme"}
        plain = {"id": "dev_example", "name": "Example", "verified": False}
        apps, looks, tweaks, _ = catalogue_v1.parse({"items": [
            app(developer=plain, look=claim, tweak=claim),
            {"id": "dusk", "kind": "look", "name": "Dusk", "developer": plain, "look": claim},
            {"id": "calm", "kind": "tweak", "name": "Calm", "developer": plain, "tweak": claim}]})
        self.assertEqual([(a.app_id, a.tier, a.developer) for a in apps], [("org.example.Paint", "listed", "Example")])
        self.assertEqual([(x.id, x.seal, x.by, x.line) for x in looks], [("dusk", "community", "Example", "A theme")])
        self.assertEqual([(x.id, x.seal, x.by, x.line) for x in tweaks], [("calm", "community", "Example", "A theme")])

    def test_looks_and_tweaks_follow_the_same_proof(self) -> None:
        for kind, index in (("look", 1), ("tweak", 2)):
            for name in SAYS_LUMA:
                entries = [{"id": "ours", "kind": kind, "name": "Ours", "developer": dict(LUMA, name=name), "first_party": True},
                           {"id": "theirs", "kind": kind, "name": "Theirs",
                            "developer": {"id": "dev_example", "name": name, "verified": True}}]
                ours, theirs = catalogue_v1.parse({"items": entries})[index]
                self.assertEqual((ours.seal, theirs.seal), ("luma", "community"), (kind, name))

    def test_a_local_package_has_none(self) -> None:
        self.assertEqual(seal_of(App("mine.desktop", "Mine", "", developer="Luma")), "community")
        self.assertEqual(seal_of(App("catalog:x", "X", "", developer="Luma", tier="verified",
                                     developer_verified="organization")), "community")
        self.assertEqual(seal_of(App("catalog:x", "X", "", developer="Project Luma", tier="luma")), "luma")

    def test_the_installers_catalogue_gives_the_tier_to_lumas_own_source_only(self) -> None:
        from luma_depot.native import tier_of
        catalogue = SimpleNamespace(schema_version=4)
        row = lambda tier, repository: SimpleNamespace(tier=tier, repository=repository)  # noqa: E731
        self.assertEqual(tier_of(row("luma", "luma"), catalogue), "luma")
        self.assertEqual(tier_of(row("luma", "flathub"), catalogue), "listed")
        self.assertEqual(tier_of(row("verified", "luma"), catalogue), "verified")
        self.assertEqual(tier_of(row("luma", "luma"), SimpleNamespace(schema_version=3)), "")

    def test_an_app_luma_hosts_isnt_from_luma(self) -> None:
        hosted = SimpleNamespace(kind="luma", title="Luma")
        said = lambda tier: channels.presentation(SimpleNamespace(channel=hosted, tier=tier), installable=True)  # noqa: E731
        self.assertEqual(said("luma")["source_label"], "From Luma")
        self.assertEqual(said("verified")["source_label"], "From Luma Depot")


class WhereItCounts(unittest.TestCase):
    def test_a_name_doesnt_install_an_app(self) -> None:
        made = world(named("Luma"))
        item = made.item("app", "org.example.Paint")
        self.assertEqual(made.on_devices(item), ())
        self.assertNotEqual(rules.row_action(item, made)[0], "open")

    def test_our_apps_are_where_they_are_installed(self) -> None:
        ours = [app(i, LUMA, first_party=True) for i in ("org.projectluma.Notes", "org.projectluma.Tide", OWN_ID)]
        made = world(*ours, installed=("org.projectluma.Notes",))
        here = {i["id"]: made.on_devices(made.item("app", i["id"])) for i in ours}
        self.assertEqual(here, {"org.projectluma.Notes": ("here",), "org.projectluma.Tide": (), OWN_ID: ("here",)})
        off = made.with_on(made.item("app", "org.projectluma.Notes"), "here", False)
        self.assertEqual(off.on_devices(off.item("app", "org.projectluma.Notes")), ())

    def test_lists_and_filters(self) -> None:
        made = world(named("Luma"), app("org.projectluma.Notes", LUMA, first_party=True))
        filtered = lambda *seals: [i.id for i in rules.narrowed(made, rules.Narrowing(seals=list(seals)))]  # noqa: E731
        self.assertEqual(filtered("luma"), ["org.projectluma.Notes"])
        self.assertEqual(filtered("community"), ["org.example.Paint"])
        self.assertEqual([i.id for i in rules.recently_updated(made)], ["org.example.Paint"])

    def test_the_merged_entry_takes_the_listings_word(self) -> None:
        provider = App("catalog:paint", "Paint", "Draw", developer="Luma", slug="paint", flatpak_id="org.example.Paint",
                       tier="verified", developer_verified="organization")
        made = world(named("Luma", slug="paint"), catalogue=Catalogue(apps=(provider,), categories=()))
        self.assertEqual([(i.id, i.seal) for i in made.items("app")], [("catalog:paint", "community")])


class Names(unittest.TestCase):
    def test_which_names_say_luma(self) -> None:
        self.assertEqual([n for n in SAYS_LUMA if not reads_as_luma(n)], [])
        self.assertEqual([n for n in OTHER_NAMES if reads_as_luma(n)], [])

    def test_names_are_one_clean_short_line_everywhere(self) -> None:
        name = "Example‮\n ✓ " + "x" * 200
        item = world(named(name)).item("app", "org.example.Paint")
        look = Look("dusk", "Dusk", name, "verified", "Theme", "")
        for shown in (item.by, look.by, App("a", "A", "", developer=name).developer, App("a", "A", "", source_title=name).source_title):
            self.assertTrue(shown.startswith("Example xxx"), shown)
            self.assertLessEqual(len(shown), 64)
            self.assertNotRegex(shown, "[\n✓‮]")
        self.assertEqual(world(named("✓✓")).item("app", "org.example.Paint").by, "Unknown developer")

    def test_answers_to_reviews_come_from_the_developer(self) -> None:
        from luma_depot.reviews import reply_from
        from luma_installer.depot_reviews import parse_page
        theirs, ours = App("a", "A", "", tier="verified"), App("b", "B", "", tier="luma")
        self.assertEqual(reply_from("Luma", theirs), "Reply from the developer")
        self.assertEqual(reply_from("Luma", ours), "Reply from the developer, Luma")
        self.assertEqual(reply_from("Example", theirs), "Reply from the developer, Example")
        page = parse_page({"reviews": [{"id": "1", "rating": 5, "author": {"name": "Ann ✓‮"},
                                        "reply": {"body": "Thanks", "developer": {"name": "Example\n ✓"}}}]})
        self.assertEqual((page.reviews[0].author, page.reviews[0].reply.author), ("Ann", "Example"))


class OnScreen(unittest.TestCase):
    """The seal as the facts card (desktop, phone) draws it."""

    def seal(self, entry):
        import gi
        gi.require_version("Gtk", "4.0")
        from gi.repository import Gdk, Gtk
        if not Gtk.init_check() or Gdk.Display.get_default() is None:  # (asked again, init_check only says yes)
            self.skipTest("no display")
        try:
            from luma_depot.parts.facts_card import facts_card
        except (ImportError, ValueError) as error:
            self.skipTest(f"no kit: {error}")
        made = world(entry)
        found, todo = [], [facts_card(made, made.items("app")[0])]
        while todo:
            widget = todo.pop()
            if widget.has_css_class("dq-seal"):
                words, child = [], widget.get_first_child()
                while child is not None:
                    words += [child.get_label()] if isinstance(child, Gtk.Label) else []
                    child = child.get_next_sibling()
                found.append((next(c for c in widget.get_css_classes() if c in ("luma", "verified", "community")), words))
            child = widget.get_first_child()
            while child is not None:
                todo.append(child)
                child = child.get_next_sibling()
        return found

    def test_every_maker_has_a_seal_and_only_luma_has_lumas(self) -> None:
        self.assertEqual(self.seal(app("org.projectluma.Notes", LUMA, first_party=True)), [("luma", ["Luma"])])
        self.assertEqual(self.seal(app("org.projectluma.Notes", dict(LUMA, name="Luma"), first_party=True)), [("luma", [])])
        self.assertEqual(self.seal(named("Luma")), [("community", ["Community"])])
        self.assertEqual(self.seal(named("Community", False)), [("community", ["Community"])])
        self.assertEqual(self.seal(named("Example")), [("verified", ["Verified"])])


if __name__ == "__main__":
    unittest.main()
