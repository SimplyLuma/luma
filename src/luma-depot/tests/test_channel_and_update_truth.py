# SPDX-License-Identifier: Apache-2.0
"""Updates says only what is true: the release channel the update service reports (never an assumed
Stable), the version an update really brings (never an older one, never a commit id), and an update
that asks for more is approved where it is listed."""
import gzip
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from luma_depot import native
from luma_depot.model import rules
from luma_depot.model.live import LiveStore, update_label
from luma_depot.model.world import PendingUpdate
from luma_depot.providers import InstalledApp, Permission

try:  # the page needs the platform's typelibs (the package build has them)
    from luma_depot.pages.updates import UpdatesPage
except (ImportError, ValueError):
    UpdatesPage = None

COMMIT = "4b0cf156fc40" + "0" * 52


class OwnPartsOfLuma(unittest.TestCase):
    """A computer that keeps an older copy of a part of Luma is never called up to date."""

    def world(self, *own):
        from luma_depot.model.live import _system
        from luma_installer import depot_system_update as su
        system = _system(su.from_values({"State": "idle", "Managed": True, "Channel": "nightly",
                                         "BootedVersion": "1.0.0", "BootedName": "Luma", "LastCheck": 1,
                                         "OwnPackages": [{"name": n, "order": o} for n, o in own]}, "dbus"))
        return SimpleNamespace(pending=(), system=system)

    def lead(self, world):
        return rules.updates_lead(world, system_waiting=False, checked="now")

    def test_unchanged(self):
        world = self.world()
        self.assertEqual(rules.luma_current_title(world.system), "Luma is up to date")
        self.assertEqual((self.lead(world), world.system.own), ("Everything is up to date · checked now", ()))

    def test_held_back(self):
        world = self.world(("gnome-shell", "older"), ("gnome-shell-common", "older"), ("mutter", "older"))
        self.assertEqual(rules.luma_current_title(world.system), "Up to date, except 2 parts of Luma")
        self.assertEqual(self.lead(world), "Up to date, except 2 parts of Luma · checked now")
        self.assertEqual(len(world.system.own), 1)

    def test_newer_is_up_to_date(self):
        world = self.world(("mutter", "newer"))
        self.assertEqual(rules.luma_current_title(world.system), "Luma is up to date")
        self.assertEqual(world.system.own, ("Your own version of windows stays.",))


class UpdateLabels(unittest.TestCase):
    def test_a_newer_version_is_named(self):
        self.assertEqual(update_label("0.2.10.39", "0.2.10.40"), "0.2.10.40")
        self.assertEqual(update_label("", "1.2"), "1.2")

    def test_an_older_label_or_a_commit_is_not_a_version(self):
        self.assertEqual(update_label("1.0.171", "1.0.158"), "")       # a stale catalogue's release
        self.assertEqual(update_label("0.2.10.39", "0.2.10.36"), "")
        self.assertEqual(update_label("0.1.4", "4b0cf156fc40"), "")    # an older host's commit prefix
        self.assertEqual(update_label("0.1.4", COMMIT), "")
        self.assertEqual(update_label("0.1.4", "new"), "")
        self.assertEqual(update_label("1", "20261204"), "20261204")    # a date version is a version

    def test_the_line_never_shows_a_downgrade(self):
        self.assertEqual(PendingUpdate("a", ("here",), "0.1.4", "0.1.6", "").change, "0.1.4 → 0.1.6")
        self.assertEqual(PendingUpdate("a", ("here",), "1.0.171", "", "").change, "1.0.171 · New build")
        self.assertEqual(PendingUpdate("a", ("here",), "1.0.171", "1.0.171", "").change, "1.0.171 · New build")
        self.assertEqual(PendingUpdate("a", ("here",), "", "", "").change, "New build")

    def test_a_build_without_a_version_is_still_an_update(self):
        self.assertTrue(InstalledApp("a", "1", 0, update_commit="b" * 64).has_update)
        self.assertFalse(InstalledApp("a", "1", 0).has_update)


def _appstream(directory: Path, components: list[tuple[str, list[tuple[str, str]]]]) -> Path:
    parts = ['<?xml version="1.0"?><components version="0.8" origin="luma">']
    for bundle, releases in components:
        name = bundle.split("/")[1]
        rel = "".join(f'<release version="{v}" timestamp="{t}"/>' for v, t in releases)
        parts.append(f'<component type="desktop-application"><id>{name}</id>'
                     f'<bundle type="flatpak">{bundle}</bundle><releases>{rel}</releases></component>')
    parts.append("</components>")
    path = directory / "appstream.xml.gz"
    with gzip.open(path, "wt", encoding="utf-8") as stream:
        stream.write("".join(parts))
    return path


class Ref:
    def __init__(self, name, branch, version, commit="a" * 64, origin="luma"):
        self.name, self.branch, self.version, self.commit, self.origin = name, branch, version, commit, origin

    def get_name(self): return self.name
    def get_kind(self): return 0
    def get_arch(self): return "x86_64"
    def get_branch(self): return self.branch
    def get_origin(self): return self.origin
    def get_commit(self): return self.commit
    def get_appdata_version(self): return self.version
    def format_ref(self): return f"app/{self.name}/x86_64/{self.branch}"
    def load_metadata(self, _c): return b"[Application]\nname=x\n"


class RemoteVersions(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        _appstream(self.dir, [
            ("app/com.rhyme.viola/x86_64/beta", [("0.2.10.40", "1795910400"), ("0.2.10.39", "1795000000")]),
            ("app/com.rhyme.viola/x86_64/stable", [("0.2.10", "1788134400")]),
            ("app/org.projectluma.Notes/x86_64/beta", [("0.1.6", "1795910400")]),
            ("app/com.discordapp.Discord/x86_64/stable", [("1.0.171", "1795392000")]),
            ("app/org.example.Old/x86_64/stable", [("1.0", "1")]),
        ])
        remote = SimpleNamespace(get_appstream_dir=lambda _a: SimpleNamespace(get_path=lambda: str(self.dir)))
        self.installation = SimpleNamespace(get_remote_by_name=lambda _n, _c: remote)

    def test_the_version_of_the_same_branch(self):
        self.assertEqual(native.remote_version(self.installation, Ref("com.rhyme.viola", "beta", "")), "0.2.10.40")
        self.assertEqual(native.remote_version(self.installation, Ref("com.rhyme.viola", "stable", "")), "0.2.10")
        self.assertEqual(native.remote_version(self.installation, Ref("org.example.Missing", "stable", "")), "")

    def test_no_document_names_no_version(self):
        broken = SimpleNamespace(get_remote_by_name=lambda _n, _c: (_ for _ in ()).throw(ValueError("no remote")))
        self.assertEqual(native.remote_version(broken, Ref("com.rhyme.viola", "beta", "")), "")

    def check(self, refs, changes=(), first_party=()):
        remote = SimpleNamespace(get_metadata=lambda: SimpleNamespace(get_size=lambda: 1), get_commit=lambda: "b" * 64,
                                 get_download_size=lambda: 10)
        installation = SimpleNamespace(get_is_user=lambda: False, get_remote_by_name=self.installation.get_remote_by_name,
                                       fetch_remote_ref_sync=lambda *a: remote,
                                       get_path=lambda: SimpleNamespace(get_path=lambda: "/var/lib/flatpak"))
        with (patch("luma_installer.depot_flatpak.pending_updates", return_value=[(installation, r) for r in refs]),
              patch("luma_installer.depot_flatpak.metadata_text", return_value=""),
              patch.object(native.depot_permissions, "from_metadata", return_value=None),
              patch.object(native.depot_permissions, "diff", return_value=()),
              patch.object(native, "change_rows", return_value=tuple(changes)),
              patch("luma_installer.flatpak_guard.luma_origin",
                    side_effect=lambda app, data_home=None, base=None: app in first_party),
              patch.object(native.Gio.NetworkMonitor, "get_default",
                           lambda: SimpleNamespace(get_network_available=lambda: True)),
              patch.object(native, "_installations", return_value=())):
            return native.NativeInstallation()._check_updates()

    def test_a_first_party_update_is_never_held_for_review(self):
        widened = (Permission("devices.all", "Camera and microphone", "", notable=True, change="added"),)
        refs = [Ref("org.projectluma.Notes", "beta", "0.1.4"), Ref("com.discordapp.Discord", "stable", "1.0.171",
                                                                    origin="flathub")]
        found = self.check(refs, changes=widened, first_party={"org.projectluma.Notes"})
        self.assertEqual(found["org.projectluma.Notes"]["changes"], ())
        self.assertNotIn("Asks for more", found["org.projectluma.Notes"]["summary"])
        # A third-party app, and a Luma name not installed from the luma remote, still wait for review.
        self.assertEqual(found["com.discordapp.Discord"]["changes"], widened)
        self.assertIn("Asks for more", found["com.discordapp.Discord"]["summary"])
        found = self.check(refs[:1], changes=widened)
        self.assertEqual(found["org.projectluma.Notes"]["changes"], widened)

    def test_the_remote_names_the_update_never_the_catalogue(self):
        found = self.check([Ref("com.rhyme.viola", "beta", "0.2.10.39"), Ref("org.projectluma.Notes", "beta", "0.1.4"),
                            Ref("com.discordapp.Discord", "stable", "1.0.171", origin="flathub")])
        self.assertEqual(found["com.rhyme.viola"]["version"], "0.2.10.40")
        self.assertEqual(found["org.projectluma.Notes"]["version"], "0.1.6")
        self.assertEqual(found["com.discordapp.Discord"]["version"], "1.0.171")  # a rebuild of the same version
        self.assertEqual(found["com.discordapp.Discord"]["summary"], "A new build of this version")

    def test_an_older_version_is_never_offered(self):
        self.assertEqual(self.check([Ref("org.example.Old", "stable", "2.0")]), {})

    def test_an_unnamed_build_carries_no_made_up_version(self):
        found = self.check([Ref("org.example.Missing", "stable", "1.0")])
        self.assertEqual(found["org.example.Missing"]["version"], "")
        self.assertEqual(found["org.example.Missing"]["commit"], "b" * 64)


def _store(state, busy=""):
    store = LiveStore.__new__(LiveStore)
    store.system = SimpleNamespace(state=state, busy=busy)
    return store


def _state(**values):
    base = dict(service=True, managed=True, channel="beta", adoptable=False, unmanaged_reason="")
    base.update(values)
    return SimpleNamespace(**base)


class Channel(unittest.TestCase):
    def test_the_channel_followed(self):
        self.assertEqual(_store(_state(channel="Nightly")).channel, "nightly")

    def test_following_none_is_never_called_stable(self):
        # Booted from another source (a preview remote): the service reports no channel.
        store = _store(_state(managed=False, channel="", adoptable=True, unmanaged_reason="other-origin"))
        self.assertEqual(store.channel, "")
        can, words = store.adoption()
        self.assertTrue(can)
        self.assertIn("somewhere other than a Luma update channel", words)

    def test_why_it_cannot_follow_one(self):
        store = _store(_state(managed=False, channel="", adoptable=False, unmanaged_reason="busy"))
        self.assertEqual(store.adoption()[0], False)
        self.assertIn("Restart to finish that change", store.adoption()[1])
        self.assertEqual(_store(None).channel, "")
        self.assertEqual(_store(_state(service=False, managed=False)).adoption()[0], False)
        self.assertEqual(_store(_state()).adoption(), (False, ""))

    def test_adopting_asks_the_service(self):
        calls, toasts = [], []
        store = _store(_state(managed=False, channel="", adoptable=True))
        store.world = object()
        store.system.call = lambda method, *a, then=None, failed=None: calls.append((method, a, then, failed))
        store.adopt_channel("beta", lambda _w, words: toasts.append(words))
        self.assertEqual(calls[0][:2], ("AdoptChannel", ("beta",)))
        calls[0][3]("Luma could not start following that channel.")
        self.assertEqual(toasts, ["", "Luma could not start following that channel."])

    def test_the_adopt_question(self):
        decision = rules.adopt_decision("beta")
        self.assertEqual((decision.title, decision.action), ("Start following Beta?", "Start following"))
        self.assertIn("Nothing changes until you restart", decision.body)


@unittest.skipIf(UpdatesPage is None, "needs the platform typelibs")
class ApproveInPlace(unittest.TestCase):
    def page(self, held):
        self.grown, self.updated, self.opened = [], [], []
        store = SimpleNamespace(installer=None, held=lambda _i: held, busy=set(), progress={},
                                permission_changes=lambda _i: (Permission("talk", "Talks to other apps", "",
                                                                          change="added"),),
                                update=lambda item, devices, done, approve=False: self.updated.append(approve))
        center = SimpleNamespace(grow=lambda key, widget, anchor=None: self.grown.append((key, widget)),
                                 fold_panel=lambda: None)
        shell = SimpleNamespace(store=store, center=center, done=lambda *_a: None, app_update_run=lambda: None)
        return UpdatesPage(shell)

    def test_a_held_update_grows_the_bar_and_updates_there(self):
        page = self.page(held=True)
        item = SimpleNamespace(id="org.projectluma.Notes", name="Notes")
        with patch("luma_depot.pages.common.opener", side_effect=AssertionError("no page jump")):
            page.update_app(item, ("here",))
        self.assertEqual(self.updated, [])
        key, build = self.grown[0]
        self.assertEqual(key, "approve:org.projectluma.Notes")
        from gi.repository import Gdk, Gtk
        # init_check() answers True without a display; widgets then crash in the package build.
        if not Gtk.init_check() or Gdk.Display.get_default() is None:
            return  # no display: the panel itself is checked where there is one
        panel = build()
        buttons = []
        child = panel.get_last_child().get_first_child()
        while child is not None:
            buttons.append(child)
            child = child.get_next_sibling()
        buttons[-1].emit("clicked")  # Allow & update
        self.assertEqual(self.updated, [True])

    def test_an_update_that_asks_for_nothing_more_just_runs(self):
        page = self.page(held=False)
        page.update_app(SimpleNamespace(id="a", name="A"), ("here",))
        self.assertEqual((self.updated, self.grown), ([False], []))


if __name__ == "__main__":
    unittest.main()
