# SPDX-License-Identifier: Apache-2.0
"""Apps you use (layered packages, Android apps, AppImages): recorded by their one id, offered in one tap on the other
devices and never installed on their own; Apps follow me (on | ask | off); Depot's "Also on" chips."""
from __future__ import annotations

import tempfile
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

from test_apps_follow import Device, record

from luma_connect_sync import apps, apps_used
from luma_connect_sync.sync import NOT_YET_RECHECK, Sync

FIREFOX_META = """<?xml version="1.0"?><component type="desktop-application"><id>org.mozilla.firefox</id>
<name>Firefox</name><name xml:lang="de">Firefox</name><launchable type="desktop-id">org.mozilla.firefox.desktop</launchable></component>"""
VLC_META = """<?xml version="1.0"?><component type="desktop"><id>org.videolan.vlc</id><name>VLC media player</name>
<launchable type="desktop-id">vlc.desktop</launchable></component>"""


def used(source: str, app: str, name: str = "", **extra) -> dict:
    value = {"kind": "used", "source": source, "id": app, "name": name or app, "class": "computer", "from": "dell", **extra}
    if source in {"rpm", "android"}:
        value.setdefault("package", extra.get("package") or app.rsplit(".", 1)[-1])
    return value


def entry(app: str, name: str, backend: str = "flatpak", arches=("x86_64", "aarch64"), source_id: str = "") -> SimpleNamespace:
    return SimpleNamespace(id=name.lower(), app_id=app, source_id=source_id or app, name=name, backend=backend, architectures=arches)


class PackageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        (self.root / "applications").mkdir()
        (self.root / "metainfo").mkdir()
        self.files: dict[str, list[str]] = {}
        self.requires: dict[str, list[str]] = {}
        for patch in (unittest.mock.patch.object(apps_used, "SYSTEM_APPLICATIONS", self.root / "applications"),
                      unittest.mock.patch.object(apps_used, "METAINFO", (self.root / "metainfo",)),
                      unittest.mock.patch.object(apps_used, "_run", self.rpm)):
            patch.start()
            self.addCleanup(patch.stop)

    def rpm(self, arguments, timeout=60):
        if arguments[:2] == ["rpm", "-ql"]:
            return "\n".join(self.files.get(arguments[2], [])) + "\n"
        if arguments[:3] == ["rpm", "-q", "--qf"] and "REQUIRENAME" in arguments[3]:
            return "\n".join(self.requires.get(arguments[4], [])) + "\n"
        return ""

    def add(self, package: str, desktops: dict[str, str], meta: dict[str, str] | None = None) -> None:
        paths = []
        for file, body in desktops.items():
            path = self.root / "applications" / file
            path.write_text(body)
            paths.append(str(path))
        for file, body in (meta or {}).items():
            path = self.root / "metainfo" / file
            path.write_text(body)
            paths.append(str(path))
        self.files[package] = paths + ["/usr/bin/" + package]

    def test_the_appstream_id_names_the_app(self) -> None:
        self.add("firefox", {"org.mozilla.firefox.desktop": "[Desktop Entry]\nName=Firefox\nType=Application\n"},
                 {"org.mozilla.firefox.appdata.xml": FIREFOX_META})
        self.assertEqual(apps_used.package_app("firefox"), {"id": "org.mozilla.firefox", "name": "Firefox"})

    def test_the_main_launcher_of_several(self) -> None:
        hidden = "[Desktop Entry]\nName=Open DVD\nNoDisplay=true\n"
        self.add("vlc", {"vlc.desktop": "[Desktop Entry]\nName=VLC media player\n", "vlc-opendvd.desktop": hidden},
                 {"org.videolan.vlc.appdata.xml": VLC_META})
        self.assertEqual(apps_used.package_app("vlc")["id"], "org.videolan.vlc")

    def test_a_package_that_pulls_the_app_in(self) -> None:
        """Fedora's transmission has no launcher; it requires transmission-gtk, which has."""
        self.files["transmission"] = ["/usr/share/doc/transmission/README"]
        self.requires["transmission"] = ["rpmlib(PayloadIsZstd)", "transmission-gtk(x86-64)"]
        self.add("transmission-gtk", {"transmission-gtk.desktop": "[Desktop Entry]\nName=Transmission\n"})
        self.assertEqual(apps_used.package_app("transmission"), {"id": "transmission-gtk", "name": "Transmission"})

    def test_a_package_with_no_launcher_is_not_an_app(self) -> None:
        self.files["htop"] = ["/usr/bin/htop"]
        self.assertIsNone(apps_used.package_app("htop"))


class AndroidListTests(unittest.TestCase):
    def test_launchers_and_valet_records_without_the_runtimes_own(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            folder = Path(home) / "applications"
            folder.mkdir()
            for package, name in (("com.whatsapp", "WhatsApp"), ("com.android.settings", "Settings"),
                                  ("com.google.android.gms", "microG"), ("org.lineageos.jelly", "Browser")):
                (folder / f"waydroid.{package}.desktop").write_text(f"[Desktop Entry]\nName={name}\n")
            valet = [{"format": "android", "package": "com.openai.chatgpt", "name": "ChatGPT", "source": "/home/nick/Downloads/x.apkm",
                      "reviewed_details": {"Native processors": "arm64-v8a, x86_64"}}]
            with unittest.mock.patch.dict("os.environ", {"XDG_DATA_HOME": home}), \
                    unittest.mock.patch.object(apps_used, "_valet_records", lambda: valet):
                apps._ANSWERS.clear()
                rows = apps_used._android_apps()
        self.assertEqual([r["id"] for r in rows], ["com.openai.chatgpt", "com.whatsapp"])
        self.assertEqual(rows[0]["abis"], ["arm64-v8a", "x86_64"])
        self.assertFalse(any("/" in str(value) for value in rows[0].values()), "never a local path")


class AndroidModRemovedTests(unittest.TestCase):
    def test_left_behind_launchers_are_not_apps_without_the_mod(self) -> None:
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as handlers:
            folder = Path(home) / "applications"
            folder.mkdir()
            (folder / "waydroid.com.whatsapp.desktop").write_text("[Desktop Entry]\nName=WhatsApp\n")
            with unittest.mock.patch.dict("os.environ", {"XDG_DATA_HOME": home, "LUMA_APP_FORMAT_HANDLERS": handlers}), \
                    unittest.mock.patch.object(apps_used.shutil, "which", return_value="/usr/bin/waydroid"):
                apps._ANSWERS.clear()
                self.assertFalse(apps_used.android_mod_installed())
                self.assertEqual(apps_used.android_apps(), [])
                self.assertIsNone(apps_used.android_runtime())
                (Path(handlers) / "android.json").write_text(
                    '{"kind": "android", "name": "Android", "module": "luma_android.app_format", "desktop_prefix": "waydroid."}')
                apps._ANSWERS.clear()
                self.assertTrue(apps_used.android_mod_installed())
                self.assertEqual([row["id"] for row in apps_used.android_apps()], ["com.whatsapp"])
                self.assertEqual(apps_used.android_runtime(), {"store": ""})


class ResolveTests(unittest.TestCase):
    catalogue = SimpleNamespace(applications=(entry("org.mozilla.firefox", "Firefox"), entry("", "ChatGPT", "rpm", source_id="chatgpt"),
                                              entry("com.valvesoftware.Steam", "Steam", arches=("x86_64",))))

    def resolve(self, value, arch="aarch64", runtime=None):
        with unittest.mock.patch.object(apps_used, "host_userland", lambda: "fedora-44"):
            return apps_used.resolve(value, arch=arch, catalogue=self.catalogue, runtime=runtime)

    def test_a_fedora_package_is_rebuilt_from_fedora(self) -> None:
        offer = self.resolve(used("rpm", "org.mozilla.firefox", "Firefox", package="firefox", fedora=True))
        self.assertEqual((offer["via"], offer["package"], offer["userland"]), ("store", "firefox", "fedora-44"))

    def test_a_vendor_package_goes_to_its_depot_listing(self) -> None:
        offer = self.resolve(used("rpm", "com.openai.chatgpt", "ChatGPT", package="chatgpt", fedora=False, vendor="OpenAI"))
        self.assertEqual((offer["via"], offer["listing"]), ("depot", "chatgpt"))

    def test_a_listing_without_this_cpu_is_not_yet(self) -> None:
        with self.assertRaises(apps.NotYet) as raised:
            self.resolve(used("appimage", "steam", "Steam"))
        self.assertEqual(str(raised.exception), "No ARM version yet")

    def test_a_vendor_package_nobody_lists_names_its_maker(self) -> None:
        with self.assertRaises(apps.Unavailable) as raised:
            self.resolve(used("rpm", "com.example.Tool", "Tool", package="tool", fedora=False, vendor="Example"))
        self.assertIn("Example", str(raised.exception))
        self.assertNotIsInstance(raised.exception, apps.NotYet)

    def test_android_needs_the_runtime_and_this_cpus_build(self) -> None:
        app = used("android", "com.whatsapp", "WhatsApp", abis=["x86"])
        with self.assertRaises(apps.Unavailable):
            self.resolve(app, runtime=None)
        with self.assertRaises(apps.NotYet):
            self.resolve(app, runtime={"store": ""})
        self.assertEqual(self.resolve(app, arch="x86_64", runtime={"store": "com.aurora.store"})["store"], "com.aurora.store")
        self.assertEqual(self.resolve(used("android", "com.kick.mobile"), runtime={"store": ""})["via"], "android", "no ABI list: offered")


class FollowTests(unittest.TestCase):
    def test_apps_you_use_are_offered_never_installed(self) -> None:
        surface = Device({"used:rpm:org.mozilla.firefox": used("rpm", "org.mozilla.firefox", "Firefox", package="firefox", fedora=True)}, set())
        with unittest.mock.patch.object(apps_used, "host_userland", lambda: "fedora-44"):
            self.assertEqual(surface.cycle(available=set()), [])
        state = surface.local.get("install:used:org.mozilla.firefox")
        self.assertEqual((state["state"], state["offer"]["via"]), ("offered", "store"))
        self.assertEqual([r["offer"]["via"] for r in surface.offers()], ["store"])
        self.assertNotIn("org.mozilla.firefox", surface.restore(), "Valet's restore list stays as it was")

    def test_one_row_per_app_native_before_android(self) -> None:
        zone = {"used:android:com.openai.chatgpt": used("android", "com.openai.chatgpt", "ChatGPT"),
                "used:rpm:com.openai.chatgpt": used("rpm", "com.openai.chatgpt", "ChatGPT", package="chatgpt", fedora=False, vendor="OpenAI")}
        surface = Device(zone, set())
        catalogue = SimpleNamespace(applications=(entry("", "ChatGPT", "rpm", source_id="chatgpt"),))
        with unittest.mock.patch.object(apps_used, "_catalogue", lambda: catalogue):
            surface.cycle(available=set())
        rows = surface.offers()
        self.assertEqual([(r["app"], r["offer"]["via"]) for r in rows], [("com.openai.chatgpt", "depot")])

    def test_an_app_here_in_another_format_is_not_installed_again(self) -> None:
        """The Dell's layered VLC (org.videolan.vlc) is Flathub's org.videolan.VLC."""
        dell = Device({"flatpak:org.videolan.VLC": record("org.videolan.VLC", **{"from": "surface"})}, set())
        dell.present_ids = {"org.videolan.vlc"}
        self.assertEqual(dell.cycle(available={"org.videolan.VLC"}, arch="x86_64"), [])
        self.assertEqual(dell.state("org.videolan.VLC")["state"], "ready")

    def test_a_store_app_and_a_layered_package_are_one_app(self) -> None:
        """The Surface's ChatGPT is Valet's store app built from chatgpt; the Dell layered chatgpt."""
        surface = Device({"used:rpm:com.openai.chatgpt": used("rpm", "com.openai.chatgpt", "ChatGPT", package="chatgpt", fedora=False)}, set())
        surface.present_ids = {"package:chatgpt"}
        surface.cycle(available=set())
        self.assertEqual(surface.offers(), [])
        self.assertTrue(apps_used.is_here({"kind": "store", "package": "chatgpt", "id": "rpm-chatgpt-7c11"}, {"package:chatgpt"}))
        self.assertFalse(apps_used.is_here({"kind": "flatpak", "package": "chatgpt", "id": "x.y.z"}, {"package:chatgpt"}))

    def test_ask_offers_depot_apps_instead_of_installing(self) -> None:
        surface = Device({"flatpak:org.videolan.VLC": record("org.videolan.VLC")}, set())
        surface.follow = "ask"
        self.assertEqual(surface.cycle(available={"org.videolan.VLC"}), [])
        self.assertEqual((surface.state("org.videolan.VLC")["state"], surface.offers()[0]["offer"]["via"]), ("offered", "sync"))
        self.assertEqual(surface.take_offer("org.videolan.VLC"), {"result": "queued"})
        self.assertEqual(surface.cycle(available={"org.videolan.VLC"}), ["org.videolan.VLC"], "one tap installs it")
        self.assertNotIn("asked", surface.state("org.videolan.VLC"))

    def test_a_removed_app_comes_back_only_when_asked(self) -> None:
        dell = Device({"flatpak:org.videolan.VLC": record("org.videolan.VLC")}, {"flatpak:org.videolan.VLC"})
        dell.cycle(available={"org.videolan.VLC"}, arch="x86_64")
        dell.installed.clear()
        dell.cycle(available={"org.videolan.VLC"}, arch="x86_64")
        self.assertEqual(dell.offers()[0]["state"], "removed")
        dell.take_offer("org.videolan.VLC")
        self.assertEqual(dell.cycle(available={"org.videolan.VLC"}, arch="x86_64"), ["org.videolan.VLC"])

    def test_an_unticked_chip_keeps_it_off_that_device(self) -> None:
        zone = {"flatpak:org.videolan.VLC": record("org.videolan.VLC"), "target:surface:org.videolan.vlc": {"want": False}}
        surface = Device(zone, set())
        self.assertEqual(surface.cycle(available={"org.videolan.VLC"}), [])
        self.assertEqual(surface.state("org.videolan.VLC")["reason"], "Not added on this device")

    def test_a_ticked_chip_brings_it_to_another_kind_of_device(self) -> None:
        zone = {"flatpak:org.videolan.VLC": record("org.videolan.VLC", **{"class": "handheld"}), "target:surface:org.videolan.vlc": {"want": True}}
        self.assertEqual(Device(zone, set()).cycle(available={"org.videolan.VLC"}), ["org.videolan.VLC"])

    def test_chips_are_sent_before_the_app(self) -> None:
        dell = Device({}, set())
        dell.hub.device = "dell"
        dell.set_app_targets("org.videolan.VLC", {"surface": False, "fp6": True})
        dell.cycle(available=set(), arch="x86_64")
        self.assertEqual(dell.zone["target:surface:org.videolan.vlc"]["want"], False)
        self.assertEqual(dell.zone["target:fp6:org.videolan.vlc"]["want"], True)
        self.assertEqual(dell.local.get("targets_out"), {})

    def test_no_build_here_offers_the_android_version(self) -> None:
        zone = {"flatpak:com.spotify.Client": record("com.spotify.Client"),
                "used:android:com.spotify.client": used("android", "com.spotify.client", "Spotify", package="com.spotify.client")}
        surface = Device(zone, set())
        with unittest.mock.patch.object(apps_used, "android_runtime", lambda: {"store": ""}):
            surface.cycle(available=set())
        state = surface.state("com.spotify.Client")
        self.assertEqual((state["state"], state["offer"]["via"]), ("offered", "android"))
        self.assertEqual([r["app"] for r in surface.offers()], ["com.spotify.Client"], "one row for the app")

    def test_not_yet_apps_you_use_are_watched(self) -> None:
        surface = Device({"used:android:com.whatsapp": used("android", "com.whatsapp", "WhatsApp", package="com.whatsapp", abis=["x86_64"])}, set())
        with unittest.mock.patch.object(apps_used, "android_runtime", lambda: {"store": ""}):
            surface.cycle(available=set(), now=1_000_000)
            row = surface.offers()[0]
            self.assertEqual((row["state"], row["watching"], row["reason"]), ("unavailable", True, "No ARM version yet"))
            surface.zone["used:android:com.whatsapp"] = {**surface.zone["used:android:com.whatsapp"], "abis": ["arm64-v8a", "x86_64"]}
            surface.cycle(available=set(), now=1_000_000 + 60)
            self.assertEqual(surface.offers()[0]["state"], "offered", "a changed record is looked at at once")
            self.assertLess(60, NOT_YET_RECHECK)


class SettingTests(unittest.TestCase):
    def sync(self, values: dict) -> SimpleNamespace:
        local = SimpleNamespace(store={"settings": values})
        local.get = lambda key, default=None: local.store.get(key, default)
        local.put = lambda key, value: local.store.__setitem__(key, value)
        return SimpleNamespace(local=local, device_class="computer", emit=lambda *a: None)

    def test_modes(self) -> None:
        sync = self.sync({})
        settings = lambda: Sync.settings(sync)  # noqa: E731
        self.assertEqual(settings()["apps_follow"], "on", "on by default")
        Sync.set_setting(sync, apps_follow="ask")
        self.assertEqual((settings()["apps_follow"], settings()["categories"]["apps"]), ("ask", True))
        Sync.set_setting(sync, apps_follow="off")
        self.assertEqual((settings()["apps_follow"], settings()["categories"]["apps"]), ("off", False))
        Sync.set_setting(sync, category="apps", on=True)
        self.assertEqual(settings()["apps_follow"], "ask", "turning apps back on keeps the last choice")


class DepotCallerTests(unittest.TestCase):
    """Depot, in its sandbox, may read the devices and offers and act on the person's taps; nothing else may."""

    def proc(self, root: Path, app: str, scope: str) -> Path:
        base = root / "42"
        (base / "root").mkdir(parents=True)
        (base / "stat").write_text("42 (python3) S " + " ".join(["0"] * 18) + " 777 0\n")
        (base / "root/.flatpak-info").write_text(f"[Application]\nname={app}\n")
        (base / "cgroup").write_text(f"0::/user.slice/user-1000.slice/user@1000.service/app.slice/{scope}\n")
        return root

    def test_the_app_id_must_match_its_scope(self) -> None:
        from luma_connect_sync import callers
        with tempfile.TemporaryDirectory() as tmp:
            proc = self.proc(Path(tmp), "org.projectluma.Depot", "app-flatpak-org.projectluma.Depot-1234.scope")
            self.assertEqual(callers.flatpak_app(42, proc), "org.projectluma.Depot")
        with tempfile.TemporaryDirectory() as tmp:
            proc = self.proc(Path(tmp), "org.projectluma.Depot", "app-flatpak-org.example.Other-1234.scope")
            self.assertEqual(callers.flatpak_app(42, proc), "", "a .flatpak-info that doesn't match the sandbox's scope")

    def test_only_these_methods(self) -> None:
        import importlib.util
        if importlib.util.find_spec("gi") is None:
            self.skipTest("no gi")
        from luma_connect_sync import service
        allowed = service.SANDBOXED_CALLERS["org.projectluma.Depot"]
        self.assertIn("InstallOffer", allowed)
        self.assertFalse(allowed & (service.TRUSTED_ONLY | {"SetEnabled", "SetCategory", "DeleteAppData", "SetAppsFollow"}))
        self.assertEqual(set(service.SANDBOXED_CALLERS), {"org.projectluma.Depot"})


if __name__ == "__main__":
    unittest.main()
