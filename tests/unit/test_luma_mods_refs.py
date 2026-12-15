#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Desktop Mods delivered as signed OSTree refs: offers, the build for the running OS, download, removal."""
import contextlib
import io
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src/luma-mods"))
from luma_mods import builtin_engine as engine  # noqa: E402
from luma_mods import desktops, mod_refs  # noqa: E402

REF = "luma/mods/{major}/{arch}/{name}/{channel}"
BOOTED = "b" * 64


def offer(name="hyprland"):
    return {"schema": mod_refs.OFFER_SCHEMA, "name": name, "id": f"org.projectluma.mod.{name}", "kind": "desktop",
            "title": "Hyprland", "summary": "A tiling desktop.", "ref": REF.replace("{name}", name)}


def record(name, delivered: Path, image: bytes, built_for="20261208.1"):
    return {"name": name, "kind": "desktop", "title": "Hyprland", "built_for": {"image_version": built_for},
            "layers": {"sysext": {"path": str(delivered / f"{name}.raw"), "enable": f"/etc/extensions/{name}.raw",
                                  "sha256": hashlib.sha256(image).hexdigest(), "size": len(image), "files": []}},
            "desktop": {"sessions": ["/usr/share/wayland-sessions/hyprland.desktop"], "desktop_names": ["Hyprland"]},
            "units": [], "dbus_names": [], "data": [], "user_data": [], "user_launchers": [], "state_directories": []}


class Base(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.offers = self.root / "offers"
        self.offers.mkdir()
        self.delivered = self.root / "available"
        self.repo = self.root / "repo"
        (self.root / "os-release").write_text('ID=luma\nIMAGE_VERSION=20261208.1\nSYSEXT_LEVEL=20261208.1\n')
        for patch in (mock.patch.object(mod_refs, "OFFERS", self.offers),
                      mock.patch.object(mod_refs, "REPO", self.repo),
                      mock.patch.object(mod_refs, "OS_RELEASE", self.root / "os-release")):
            patch.start()
            self.addCleanup(patch.stop)

    def write_offer(self, data):
        (self.offers / f"{data['name']}.json").write_text(json.dumps(data))


class Offers(Base):
    def test_only_well_formed_offers_count(self):
        self.write_offer(offer())
        self.write_offer({**offer("cosmic"), "ref": "luma/1/x86_64/nightly"})
        self.write_offer({**offer("kde-plasma"), "kind": "compatibility"})
        self.assertEqual(mod_refs.offers(), ["hyprland"])
        self.assertIsNone(mod_refs.offer("../hyprland"))
        shown = mod_refs.offer_manifest("hyprland")
        self.assertEqual((shown["title"], shown["kind"], shown["offered"]), ("Hyprland", "desktop", True))

    def test_the_ref_follows_the_os_channel(self):
        self.assertEqual(mod_refs.published_ref(offer()["ref"], "luma/1/aarch64/nightly"),
                         "luma/mods/1/aarch64/hyprland/nightly")
        with self.assertRaises(mod_refs.RefError):
            mod_refs.published_ref(offer()["ref"], "fedora/44/x86_64/silverblue")

    def test_a_layer_is_for_the_os_it_was_built_for(self):
        self.assertTrue(mod_refs.built_for_host({"built_for": {"image_version": "20261208.1"}}))
        self.assertFalse(mod_refs.built_for_host({"built_for": {"image_version": "20261207.3"}}))
        self.assertTrue(mod_refs.built_for_host({}))

    def test_the_remote_must_check_signatures(self):
        remotes = self.root / "remotes.d"
        remotes.mkdir()
        (remotes / "luma.conf").write_text('[remote "luma"]\nurl=https://example.invalid/repo\ngpg-verify=false\n')
        with mock.patch.object(mod_refs, "REMOTES", remotes):
            with self.assertRaises(mod_refs.RefError):
                mod_refs.remote_options("luma")
            (remotes / "luma.conf").write_text('[remote "luma"]\nurl=mirrorlist=file:///etc/luma/update-mirrorlist\n'
                                               'gpg-verify=true\ngpgkeypath=/etc/pki/ostree/luma-release.gpg\n')
            self.assertEqual(mod_refs.remote_options("luma")["gpgkeypath"], "/etc/pki/ostree/luma-release.gpg")


@unittest.skipUnless((ROOT / "image/luma-desktop/scripts/build-mod-layers.py").is_file(),
                     "needs the whole source tree (not in the package build)")
class ImageOffers(Base):
    def test_the_image_offers_every_desktop_mod_in_the_source(self):
        import importlib.util
        image = self.root / "image"
        with mock.patch.dict(os.environ, {"LUMA_SOURCE": str(ROOT), "LUMA_IMAGE_ROOT": str(image)}):
            spec = importlib.util.spec_from_file_location(
                "build_mod_layers", ROOT / "image/luma-desktop/scripts/build-mod-layers.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.desktop_offers()
        written = image / "usr/share/luma/mods/desktops"
        expected = sorted(path.parent.name for path in (ROOT / "config/mods").glob("*/desktop-mod.conf"))
        self.assertIn("hyprland", expected)
        with mock.patch.object(mod_refs, "OFFERS", written):
            self.assertEqual(mod_refs.offers(), expected)
            self.assertEqual(mod_refs.published_ref(mod_refs.offer("hyprland")["ref"], "luma/1/x86_64/nightly"),
                             "luma/mods/1/x86_64/hyprland/nightly")
            # Every desktop shipped so far is made for desktops and tablets (PRESENTATIONS' default).
            for name in expected:
                self.assertEqual(mod_refs.offer(name)["presentations"], ["desktop", "tablet"])
                self.assertEqual(mod_refs.offer_manifest(name)["presentations"], ["desktop", "tablet"])
        conf = self.root / "desktop-mod.conf"
        for text, presentations in (("DESKTOP=X\n", ["desktop", "tablet"]),
                                    ("PRESENTATIONS=(mobile tablet)  # a shell\n", ["mobile", "tablet"])):
            conf.write_text(text)
            self.assertEqual(module.conf_presentations(conf), presentations)
        for text in ("PRESENTATIONS=(phone)\n", "PRESENTATIONS=(mobile mobile)\n", "PRESENTATIONS=()\n"):
            conf.write_text(text)
            with self.assertRaises(SystemExit):
                module.conf_presentations(conf)


class FakeOstree:
    """The repository as `ostree` would answer: a ref whose history is COMMITS (newest first)."""

    def __init__(self, test, commits, image=b"layer"):
        self.test, self.commits, self.image, self.calls, self.refs = test, commits, image, [], set()

    def __call__(self, *args, check=True, timeout=0):
        self.calls.append(args)
        out, code = "", 0
        if args[0] == "rev-parse":
            if args[1].endswith("^"):
                index = [c["id"] for c in self.commits].index(args[1][:-1]) + 1
                out, code = (self.commits[index]["id"], 0) if index < len(self.commits) else ("", 1)
            elif ":" in args[1]:
                out = self.commits[0]["id"]
        elif args[0] == "show":
            key = args[1].split("=", 1)[1].removeprefix(mod_refs.META)
            commit = next(c for c in self.commits if c["id"] == args[2])
            out = f"'{commit.get(key, '')}'"
        elif args[0] == "checkout":
            staging = Path(args[-1])
            staging.mkdir(parents=True)
            (staging / "hyprland.raw").write_bytes(self.image)
            (staging / "hyprland.json").write_text(json.dumps(record("hyprland", self.test.delivered, b"layer")))
        elif args[0] == "pull" and args[1] == "--commit-metadata-only":
            self.refs.add(f"{args[-2]}:{args[-1]}")
        elif args[0] == "refs" and args[1:2] == ("--create",):
            self.refs.add(args[2])
        elif args[0] == "refs" and args[1:2] == ("--delete",):
            self.refs.discard(args[2])
        elif args[0] == "refs" and args[1:] == ():
            out = "\n".join(sorted(self.refs))
        if check and code:
            raise mod_refs.RefError("failed")
        return subprocess.CompletedProcess(args, code, out, "")


def commit(cid, os_commit, name="hyprland"):
    return {"id": cid * 64, "name": name, "kind": "desktop", "os-commit": os_commit, "layer-size": "5"}


class Fetch(Base):
    def setUp(self):
        super().setUp()
        self.write_offer(offer())
        patch = mock.patch.object(mod_refs, "prepare_repo", lambda remote: (self.repo / "config").parent.mkdir(
            parents=True, exist_ok=True) or (self.repo / "config").write_text(""))
        patch.start()
        self.addCleanup(patch.stop)

    def fetch(self, fake):
        with mock.patch.object(mod_refs, "ostree", fake):
            return mod_refs.fetch("hyprland", "luma", "luma/1/x86_64/nightly", BOOTED, self.delivered)

    def test_the_build_for_the_running_os_is_found_in_the_history(self):
        fake = FakeOstree(self, [commit("c", "d" * 64), commit("a", BOOTED)])
        result = self.fetch(fake)
        self.assertEqual(result["commit"], "a" * 64)
        self.assertEqual(result["ref"], "luma/mods/1/x86_64/hyprland/nightly")
        self.assertIn(("pull", "--commit-metadata-only", f"--depth={mod_refs.DEPTH - 1}", "luma",
                       "luma/mods/1/x86_64/hyprland/nightly"), fake.calls)
        self.assertIn(("pull", "luma", "a" * 64), fake.calls)
        self.assertEqual(sorted(p.name for p in self.delivered.iterdir()), ["hyprland.json", "hyprland.raw"])
        self.assertIn(("refs", "--delete", "luma:luma/mods/1/x86_64/hyprland/nightly"), fake.calls)

    def test_no_build_for_this_os_downloads_nothing(self):
        fake = FakeOstree(self, [commit("c", "d" * 64)])
        with self.assertRaisesRegex(mod_refs.RefError, "no download of it for this version"):
            self.fetch(fake)
        self.assertFalse(any(call[0] == "pull" and len(call) == 3 for call in fake.calls))
        self.assertFalse(self.delivered.exists() and any(self.delivered.iterdir()))
        self.assertFalse(self.repo.exists())

    def test_another_mods_commit_on_the_ref_is_refused(self):
        with self.assertRaisesRegex(mod_refs.RefError, "not this Mod"):
            self.fetch(FakeOstree(self, [commit("a", BOOTED, name="cosmic")]))
        self.assertFalse(self.repo.exists())

    def test_an_image_that_does_not_match_its_record_is_not_delivered(self):
        with self.assertRaisesRegex(mod_refs.RefError, "does not match"):
            self.fetch(FakeOstree(self, [commit("a", BOOTED)], image=b"other"))
        self.assertFalse((self.delivered / "hyprland.raw").exists())
        self.assertFalse(self.repo.exists())

    def test_drop_removes_the_pair_and_the_repository(self):
        fake = FakeOstree(self, [commit("a", BOOTED)])
        self.fetch(fake)
        with mock.patch.object(mod_refs, "ostree", fake):
            mod_refs.drop("hyprland", self.delivered)
        self.assertFalse(self.delivered.exists())
        self.assertFalse(self.repo.exists())
        self.assertIn(("refs", "--delete", "luma-mod/hyprland"), fake.calls)


class Engine(Base):
    def setUp(self):
        super().setUp()
        self.write_offer(offer())
        self.builtin = self.root / "builtin"
        self.builtin.mkdir()
        self.delivered.mkdir()
        for patch in (mock.patch.object(engine, "BUILTIN", self.builtin),
                      mock.patch.object(engine, "DELIVERED", self.delivered),
                      mock.patch.object(engine, "merged_extensions", lambda: set()),
                      mock.patch.object(engine, "desktop_sessions", lambda manifest: []),
                      mock.patch.object(engine, "_read_json", lambda path, limit=0: json.loads(path.read_text()))):
            patch.start()
            self.addCleanup(patch.stop)

    def test_an_offered_desktop_is_listed_as_a_download(self):
        with mock.patch.object(engine, "current", lambda: None):
            listing = engine.listing(desktops=True)
        [hyprland] = listing["mods"]
        self.assertEqual((hyprland["state"], hyprland["download"], hyprland["code_bytes"]), ("removed", True, 0))
        [desktop], _ = desktops.parse_listing(json.dumps(listing))
        self.assertEqual(desktops.status_words(desktop, False), "Off · downloads when you turn it on")

    def test_a_layer_for_another_os_is_held(self):
        (self.delivered / "hyprland.raw").write_bytes(b"layer")
        manifest = record("hyprland", self.delivered, b"layer", built_for="20261207.3")
        (self.delivered / "hyprland.json").write_text(json.dumps(manifest))
        with mock.patch.object(engine, "enabled", lambda manifest: True):
            described = engine.describe("hyprland")
        self.assertEqual(described["state"], "held")
        [desktop], _ = desktops.parse_listing(json.dumps({"schema": desktops.SCHEMA, "mods": [described]}))
        self.assertTrue(desktop.held and not desktop.on)
        self.assertIn("Paused after an update", desktops.status_words(desktop, False))

    def test_an_interrupted_download_leaves_nothing(self):
        journal = {"schema": engine.TRANSACTION_SCHEMA, "id": "t", "mod": "hyprland", "action": "reinstall",
                   "result": "running", "phase": "downloading", "booted": BOOTED}
        dropped = []
        with mock.patch.object(engine, "read_journal", lambda: journal), \
                mock.patch.object(engine.Journal, "save", lambda self: None), \
                mock.patch.object(mod_refs, "drop", lambda name, delivered: dropped.append(name)):
            self.assertEqual(engine.recover(), "cancelled")
        self.assertEqual(dropped, ["hyprland"])
        self.assertEqual(journal["result"], "failed")

    def test_turning_off_a_downloaded_desktop_removes_the_download(self):
        dropped = []
        journal = engine.Journal({"mod": "hyprland", "action": "remove", "phases": [], "steps": ["a"] * 5})
        with mock.patch.object(engine.Journal, "save", lambda self: None), \
                mock.patch.object(engine, "forget_sessions", lambda manifest: []), \
                mock.patch.object(engine, "image_loops", lambda path: []), \
                mock.patch.object(mod_refs, "drop", lambda name, delivered: dropped.append(name)):
            engine.finish(journal, record("hyprland", self.delivered, b"layer"))
        self.assertEqual(dropped, ["hyprland"])
        self.assertEqual(journal.record["result"], "done")
        self.assertNotIn("image_held", journal.record)

    def test_an_image_a_loop_still_backs_is_parked_until_the_loop_goes(self):
        """Never delete an image under an attached loop device: its space would stay held, out of sight."""
        (self.delivered / "hyprland.raw").write_bytes(b"layer")
        parked, loops = self.root / "freeing", {"/dev/loop0"}
        journal = engine.Journal({"mod": "hyprland", "action": "remove", "phases": [], "steps": ["a"] * 5})
        with mock.patch.object(engine.Journal, "save", lambda self: None), \
                mock.patch.object(engine, "forget_sessions", lambda manifest: []), \
                mock.patch.object(engine, "PARKED", parked), \
                mock.patch.object(engine, "image_loops", lambda path: sorted(loops)), \
                mock.patch.object(engine, "release_image", lambda path: engine.image_loops(path)), \
                mock.patch.object(engine, "LOCK", self.root / "lock"), \
                mock.patch.object(engine, "STATE", self.root / "state"), \
                mock.patch.object(engine, "run") as run, \
                mock.patch.object(engine, "detached_processes", lambda: ["42:systemd-userwor:/lib/systemd/systemd-userwork"]):
            engine.finish(journal, record("hyprland", self.delivered, b"layer"))
            # Looked after from then on: no other change or restart is needed to get the space back.
            self.assertEqual(run.call_args.args, ("systemctl", "start", "--no-block", "luma-mod-free.timer"))
            self.assertEqual(journal.record["result"], "done")
            self.assertEqual(journal.record["image_held"]["loops"], ["/dev/loop0"])
            self.assertFalse((self.delivered / "hyprland.raw").exists())
            self.assertEqual((parked / "hyprland.raw").read_bytes(), b"layer")
            run.reset_mock()
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(engine.main(["free"]), 0)
                self.assertTrue((parked / "hyprland.raw").exists())
                run.assert_not_called()
                loops.clear()
                self.assertEqual(engine.main(["free"]), 0)
            self.assertFalse(parked.exists())
            self.assertEqual(run.call_args.args, ("systemctl", "stop", "--no-block", "luma-mod-free.timer"))

    def test_image_loops_match_by_losetup_associated(self):
        result = subprocess.CompletedProcess([], 0, stdout="/dev/loop3\n", stderr="")
        with mock.patch.object(engine, "run", lambda *args, **kwargs: result):
            self.assertEqual(engine.image_loops(self.delivered / "hyprland.raw"), ["/dev/loop3"])
        with mock.patch.object(engine, "run", side_effect=FileNotFoundError("losetup")):
            self.assertEqual(engine.image_loops(self.delivered / "hyprland.raw"), [])


@unittest.skipUnless(os.getuid() == 0 and shutil.which("ostree") and shutil.which("gpg"),
                     "needs root, ostree and gpg")
class RealRepository(Base):
    """A signed server repository with two builds; the device side pulls the one for its OS commit."""

    def sh(self, *args, **kwargs):
        return subprocess.run(list(args), check=True, capture_output=True, text=True, **kwargs).stdout.strip()

    def test_pull_checkout_and_drop(self):
        gnupg = self.root / "gnupg"
        gnupg.mkdir(mode=0o700)
        self.sh("gpg", "--homedir", str(gnupg), "--batch", "--passphrase", "", "--quick-gen-key",
                "test@luma.invalid", "ed25519", "sign", "never")
        key = self.sh("gpg", "--homedir", str(gnupg), "--list-keys", "--with-colons").split("fpr:::::::::")[1][:40]
        self.sh("gpg", "--homedir", str(gnupg), "--export", "--output", str(self.root / "key.gpg"), key)
        server = self.root / "server"
        self.sh("ostree", "init", f"--repo={server}", "--mode=archive")
        ref = "luma/mods/1/x86_64/hyprland/nightly"
        parent = []
        for index, os_commit in enumerate(("e" * 64, BOOTED, "f" * 64)):
            tree = self.root / f"tree{index}"
            tree.mkdir()
            image = f"layer {index}".encode()
            (tree / "hyprland.raw").write_bytes(image)
            (tree / "hyprland.json").write_text(json.dumps(record("hyprland", self.delivered, image)))
            head = self.sh("ostree", "commit", f"--repo={server}", f"--branch={ref}", f"--tree=dir={tree}",
                           "--owner-uid=0", "--owner-gid=0", f"--gpg-sign={key}", f"--gpg-homedir={gnupg}",
                           f"--add-metadata-string={mod_refs.META}name=hyprland",
                           f"--add-metadata-string={mod_refs.META}kind=desktop",
                           f"--add-metadata-string={mod_refs.META}os-commit={os_commit}",
                           f"--add-metadata-string={mod_refs.META}layer-size={len(image)}", *parent)
            parent = [f"--parent={head}"]
        remotes = self.root / "remotes.d"
        remotes.mkdir()
        (remotes / "luma.conf").write_text(f'[remote "luma"]\nurl=file://{server}\ngpg-verify=true\n'
                                           f'gpgkeypath={self.root / "key.gpg"}\n')
        self.write_offer(offer())
        with mock.patch.object(mod_refs, "REMOTES", remotes):
            result = mod_refs.fetch("hyprland", "luma", "luma/1/x86_64/nightly", BOOTED, self.delivered)
            self.assertEqual((self.delivered / "hyprland.raw").read_bytes(), b"layer 1")
            self.assertEqual(os.stat(self.delivered / "hyprland.raw").st_nlink, 2)
            self.assertTrue(mod_refs.fetched("hyprland"))
            self.assertEqual(result["size"], 7)
            mod_refs.drop("hyprland", self.delivered)
        self.assertFalse(self.delivered.exists() or self.repo.exists())


if __name__ == "__main__":
    unittest.main()
