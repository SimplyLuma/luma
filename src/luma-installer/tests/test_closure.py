# SPDX-License-Identifier: Apache-2.0
"""Per-application userlands (ADR-052): selection, the build sandbox, the lockfile."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from luma_installer import closure
from luma_installer.closure import PackageFacts


class UserlandSelection(unittest.TestCase):
    def test_a_package_needing_a_new_c_library_rules_old_releases_out(self):
        facts = PackageFacts("deb", "app", "1", "amd64", ("libc6 (>= 2.38)", "libgtk-3-0 (>= 3.9.10) | libgtk-4-1"))
        self.assertEqual(closure.candidate_userlands(facts), ["debian-13", "ubuntu-24.04"])

    def test_newest_release_first_when_nothing_rules_one_out(self):
        facts = PackageFacts("deb", "app", "1", "amd64", ("libc6 (>= 2.17)",))
        self.assertEqual(closure.candidate_userlands(facts), ["debian-13", "ubuntu-24.04", "debian-12", "ubuntu-22.04"])

    def test_renamed_library_packages_need_a_release_that_has_them(self):
        facts = PackageFacts("deb", "app", "1", "amd64", ("libasound2t64 (>= 1.0.17)", "libc6 (>= 2.17)"))
        self.assertEqual(closure.candidate_userlands(facts), ["debian-13", "ubuntu-24.04"])
        either = PackageFacts("deb", "app", "1", "amd64", ("libasound2 (>= 1.0.17) | libasound2t64",))
        self.assertIn("debian-12", closure.candidate_userlands(either))

    def test_a_preference_reorders_and_never_adds(self):
        facts = PackageFacts("deb", "app", "1", "amd64", ("libc6 (>= 2.38)",))
        self.assertEqual(closure.candidate_userlands(facts, ("ubuntu-24.04", "debian-12")), ["ubuntu-24.04", "debian-13"])

    def test_rpm_and_appimage_go_to_fedora_newest_first(self):
        rpm = PackageFacts("rpm", "app", "1", "x86_64", ("libc.so.6(GLIBC_2.34)(64bit)", "rpmlib(PayloadIsZstd) <= 5.4.18-1"))
        self.assertEqual(closure.candidate_userlands(rpm), ["fedora-45", "fedora-44"])
        self.assertEqual(closure.candidate_userlands(PackageFacts("appimage", "app", "", "x86_64", ()))[0], "fedora-45")

    def test_every_deb_userland_names_a_keyring_and_signed_sources(self):
        for userland in closure.USERLANDS.values():
            if userland.family != "deb":
                continue
            self.assertTrue(userland.keyring.endswith(".gpg"))
            self.assertEqual(len(userland.sources), 3)
            self.assertNotIn("trusted=yes", " ".join(userland.sources))

    def test_a_stamp_points_every_source_at_the_archive_snapshot(self):
        sources = closure.USERLANDS["debian-12"].sources_at("20260901T000000Z")
        self.assertTrue(all("snapshot.debian.org" in line and "20260901T000000Z" in line for line in sources))
        self.assertTrue(all("check-valid-until=no" in line for line in sources))


    def test_ubuntu_on_arm_reads_the_ports_archive(self):
        noble = closure.USERLANDS["ubuntu-24.04"]
        for architecture in ("aarch64", "armhf"):
            sources = noble.sources_at("", architecture)
            self.assertEqual(len(sources), 3)
            self.assertTrue(all(line.startswith("deb http://ports.ubuntu.com/ubuntu-ports noble") for line in sources), sources)
            self.assertTrue(sources[2].startswith("deb http://ports.ubuntu.com/ubuntu-ports noble-security "))
        x86 = noble.sources_at("", "x86_64")
        self.assertTrue(x86[0].startswith("deb http://archive.ubuntu.com/ubuntu noble "))
        self.assertTrue(x86[2].startswith("deb http://security.ubuntu.com/ubuntu noble-security "))
        # The snapshot service carries every architecture under one path.
        self.assertEqual(noble.sources_at("20261101T000000Z", "aarch64"), noble.sources_at("20261101T000000Z", "x86_64"))
        # Debian has one archive for all architectures.
        self.assertEqual(closure.USERLANDS["debian-13"].sources_at("", "aarch64"), closure.USERLANDS["debian-13"].sources_at("", "x86_64"))
        with patch.object(closure, "host_architecture", return_value="aarch64"):
            self.assertIn("ports.ubuntu.com", noble.sources[0])
        with patch.object(closure, "host_architecture", return_value="x86_64"):
            self.assertIn("archive.ubuntu.com", noble.sources[0])

    def test_ubuntu_bootstrap_on_arm_uses_ports(self):
        with tempfile.TemporaryDirectory() as keys:
            (Path(keys) / "ubuntu-archive-keyring.gpg").write_bytes(b"key")
            with patch.dict("os.environ", {"LUMA_USERLAND_KEYS": keys}):
                arm = closure.debootstrap_command(closure.USERLANDS["ubuntu-24.04"], Path("/r"), Path("/c"), "aarch64")
                x86 = closure.debootstrap_command(closure.USERLANDS["ubuntu-24.04"], Path("/r"), Path("/c"), "x86_64")
        self.assertEqual(arm[-3:], ["noble", "/r", "http://ports.ubuntu.com/ubuntu-ports"])
        self.assertIn("--arch=arm64", arm)
        self.assertEqual(x86[-1], "http://archive.ubuntu.com/ubuntu")


class Specs(unittest.TestCase):
    def test_a_32_bit_arm_package_rides_in_an_arm64_tree(self):
        facts = PackageFacts("deb", "oldapp", "1", "armhf", ("libc6 (>= 2.17)",))
        with patch.object(closure, "read_package", return_value=facts), \
                patch.object(closure, "host_architecture", return_value="aarch64"):
            spec, _candidates = closure.spec_for_file(Path("/x/oldapp.deb"))
        self.assertEqual((spec.architecture, spec.foreign_architectures), ("aarch64", ("armhf",)))
        with patch.object(closure, "read_package", return_value=facts), \
                patch.object(closure, "host_architecture", return_value="x86_64"), \
                self.assertRaises(closure.InstallerError):
            closure.spec_for_file(Path("/x/oldapp.deb"))

    def test_a_64_bit_package_that_recommends_32_bit_ones_gets_their_architecture(self):
        facts = PackageFacts("deb", "game-launcher", "1", "amd64", ("libc6 (>= 2.15)", "x-terminal | xterm"), "",
                             ("game-libs-amd64", "game-libs-i386", "libexample1:i386 (>= 2)", "i386-tools", "xdg-utils"))
        with patch.object(closure, "read_package", return_value=facts), \
                patch.object(closure, "host_architecture", return_value="x86_64"):
            spec, _candidates = closure.spec_for_file(Path("/x/game-launcher.deb"))
        self.assertEqual(spec.foreign_architectures, ("i386",))
        self.assertEqual(spec.foreign_packages, ("game-libs-i386", "libexample1:i386"))
        plain = PackageFacts("deb", "app", "1", "amd64", ("libc6",), "", ("app-armhf", "app-doc"))
        self.assertEqual(closure.foreign_packages(plain), ("", ()))
        self.assertEqual(closure.foreign_packages(PackageFacts("rpm", "app", "1", "x86_64", (), "", ("app-i386",))), ("", ()))

    def test_the_32_bit_packages_are_built_in_and_their_installer_is_put_aside(self):
        class Log:
            def __init__(self):
                self.steps = []

            def run(self, name, arguments, check=True):
                self.steps.append((name, arguments[-1], check))
                return self.answer

            answer = closure.subprocess.CompletedProcess([], 0, "", "")

        with tempfile.TemporaryDirectory() as folder:
            root, log = Path(folder), Log()
            spec = closure.Spec("game-launcher", "deb", "debian-13", foreign_packages=("game-libs-i386",))
            with patch.object(closure, "userns_prefix", return_value=[]), patch.object(closure, "_resolver", return_value=[]):
                closure._settle_deb(root, spec, [], log)
                self.assertEqual(log.steps, [("32-bit libraries game-libs-i386", "game-libs-i386", False)])
                log.answer = closure.subprocess.CompletedProcess([], 100, "", "E: Unable to locate package game-libs-i386")
                closure._settle_deb(root, spec, [], log)
                log.answer = closure.subprocess.CompletedProcess([], 100, "", "E: Failed to fetch http://deb.example.org/x.deb")
                with self.assertRaises(closure.InstallerError):
                    closure._settle_deb(root, spec, [], log)
                log.answer = closure.subprocess.CompletedProcess([], 0, "", "")
                (root / "usr/bin").mkdir(parents=True)
                (root / "usr/bin/steamdeps").touch()
                closure._settle_deb(root, spec, [], log)
            self.assertEqual(log.steps[-1], ("disable /usr/bin/steamdeps", "/usr/bin/steamdeps", True))

    STATUS = ("Package: libc6\nStatus: install ok installed\nArchitecture: amd64\nVersion: 2.41-12\n\n"
              "Package: game-launcher\nStatus: install ok installed\nArchitecture: amd64\nVersion: 1\n"
              "Depends: libc6 (>= 2.15), xz-utils\nRecommends: game-libs-amd64, game-libs-i386, xdg-utils\n"
              "Description: a launcher\n Recommends: nothing-i386\n\n")

    def test_what_an_older_builder_left_out_of_a_deb(self):
        record = {"userland": "debian-13", "origin": {"package": "game-launcher"}, "packages": []}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.assertEqual(closure.behind(record, root), [])
            (root / "var/lib/dpkg").mkdir(parents=True)
            (root / "var/lib/dpkg/status").write_text(self.STATUS)
            (root / "usr/bin").mkdir(parents=True)
            (root / "usr/bin/steamdeps").touch(0o755)
            self.assertEqual(closure.behind(record, root), ["32-bit game-libs-i386", "helper /usr/bin/steamdeps set aside"])
            spec = closure.Spec("game-launcher", "deb", "debian-13", package="game-launcher")
            closure.settle_like_new(spec, root)
            self.assertEqual((spec.foreign_architectures, spec.foreign_packages), (("i386",), ("game-libs-i386",)))
            (root / "usr/bin/steamdeps").chmod(0o644)
            self.assertEqual(closure.behind({**record, "foreign_packages": list(spec.foreign_packages)}, root), [])
            self.assertEqual(closure.behind({**record, "origin": {"package": "libc6"}}, root), [])

    def test_what_an_older_builder_left_out_of_a_fedora_tree(self):
        record = {"userland": "fedora-44", "origin": {"package": "app"}, "format": "appimage",
                  "packages": [[name, "1", "x86_64"] for name in closure.RPM_BASE if name != "util-linux"]}
        self.assertEqual(closure.behind(record, Path("/nonexistent")), ["program util-linux"])
        record["packages"].append(["util-linux", "1", "x86_64"])
        self.assertEqual(closure.behind(record, Path("/nonexistent")), [])

    def test_a_name_with_an_architecture_adds_that_architecture(self):
        spec = closure.spec_for_name("zsnes:i386", "debian-12")
        self.assertEqual((spec.app_id, spec.package, spec.foreign_architectures), ("zsnes", "zsnes:i386", ("i386",)))
        plain = closure.spec_for_name("mousepad", "debian-12")
        self.assertEqual((plain.app_id, plain.foreign_architectures), ("mousepad", ()))
        for bad in ("../x", "a b", "x:../y", "-rf"):
            with self.assertRaises(closure.InstallerError):
                closure.spec_for_name(bad, "debian-12")
        with self.assertRaises(closure.InstallerError):
            closure.spec_for_name("mousepad", "debian-99")


class BuildSandbox(unittest.TestCase):
    def test_package_code_sees_the_new_root_and_nothing_of_the_host(self):
        with patch.object(closure, "userns_prefix", return_value=[]), patch.object(closure, "_resolver", return_value=[]):
            arguments = closure.sandbox_in_tree(Path("/work/root"), ["apt-get", "update"])
        self.assertEqual(arguments[0], "bwrap")
        self.assertNotIn("podman", arguments)
        self.assertEqual(arguments[arguments.index("--bind") + 1:arguments.index("--bind") + 3], ["/work/root", "/"])
        for flag in ("--unshare-pid", "--unshare-ipc", "--unshare-uts", "--clearenv", "--die-with-parent"):
            self.assertIn(flag, arguments)
        bound = [arguments[i + 1] for i, value in enumerate(arguments) if value in {"--bind", "--ro-bind"}]
        self.assertEqual(bound, ["/work/root"])

    def test_a_step_that_needs_no_network_gets_none(self):
        with patch.object(closure, "userns_prefix", return_value=[]):
            self.assertIn("--unshare-net", closure.sandbox_in_tree(Path("/r"), ["true"], network=False))

    def test_without_root_the_sandbox_maps_subordinate_ids(self):
        with patch("os.geteuid", return_value=1000):
            self.assertEqual(closure.userns_prefix()[:4], ["unshare", "--user", "--map-root-user", "--map-auto"])
        with patch("os.geteuid", return_value=0):
            self.assertEqual(closure.userns_prefix(), [])

    def test_the_host_tool_sandbox_has_system_folders_read_only_and_no_home(self):
        with tempfile.TemporaryDirectory() as folder:
            host = Path(folder)
            for name in ("usr/bin", "etc", "var", "home/person", "root"):
                (host / name).mkdir(parents=True)
            (host / "bin").symlink_to("usr/bin")
            with patch.object(closure, "userns_prefix", return_value=[]), patch.object(closure, "_resolver", return_value=[]):
                arguments = closure.sandbox_on_host(["dnf5"], binds=[("/w/root", "/target", True)], target="/target", host=host)
        read_only = [(arguments[i + 1], arguments[i + 2]) for i, value in enumerate(arguments) if value == "--ro-bind"]
        self.assertEqual(read_only, [(f"{host}/usr", "/usr"), (f"{host}/etc", "/etc"), (f"{host}/var", "/var")])
        self.assertIn(("usr/bin", "/bin"), [(arguments[i + 1], arguments[i + 2]) for i, value in enumerate(arguments) if value == "--symlink"])
        self.assertEqual([(arguments[i + 1], arguments[i + 2]) for i, value in enumerate(arguments) if value == "--bind"],
                         [("/w/root", "/target")])
        self.assertEqual(arguments[arguments.index("--dev", arguments.index("/target")) + 1], "/target/dev")
        self.assertNotIn("/home", " ".join(arguments).replace(str(host), ""))

    def test_bootstrap_verifies_the_archive_signature(self):
        with tempfile.TemporaryDirectory() as keys:
            (Path(keys) / "debian-archive-keyring.gpg").write_bytes(b"key")
            with patch.dict("os.environ", {"LUMA_USERLAND_KEYS": keys}):
                command = closure.debootstrap_command(closure.USERLANDS["debian-12"], Path("/r"), Path("/c"), "x86_64")
        self.assertIn("--force-check-gpg", command)
        self.assertIn(f"--keyring={keys}/debian-archive-keyring.gpg", command)
        self.assertIn("--variant=minbase", command)
        self.assertEqual(command[-3:], ["bookworm", "/r", "http://deb.debian.org/debian"])

    def test_a_missing_keyring_stops_the_build(self):
        with tempfile.TemporaryDirectory() as empty, patch.object(closure, "KEYRING_DIRECTORIES", (empty,)), \
                patch.dict("os.environ", {"LUMA_USERLAND_KEYS": ""}):
            with self.assertRaises(closure.InstallerError):
                closure.find_keyring("debian-archive-keyring.gpg")

    def test_dnf_checks_signatures_and_installs_into_the_target_only(self):
        command = closure.dnf_command(closure.USERLANDS["fedora-45"], closure.host_architecture(), ["install", "x"])
        self.assertIn("--installroot=/target", command)
        self.assertIn("--setopt=gpgcheck=1", command)
        self.assertIn("--releasever=45", command)
        self.assertIn("gpgcheck=1", closure.FEDORA_REPOSITORIES)


class Lockfile(unittest.TestCase):
    def test_only_installed_packages_are_locked(self):
        text = "libc6\t2.36-9+deb12u13\tamd64\tii \nold\t1\tamd64\trc \nadduser\t3.134\tall\tii \n"
        self.assertEqual(closure.parse_lock(text), [["adduser", "3.134", "all"], ["libc6", "2.36-9+deb12u13", "amd64"]])

    def test_rpm_rows_have_no_status_column(self):
        self.assertEqual(closure.parse_lock("bash\t0:5.3.0-2.fc45\tx86_64\n"), [["bash", "0:5.3.0-2.fc45", "x86_64"]])

    def test_an_rpm_has_the_programs_every_fedora_desktop_has(self):
        # Steam's client runs getopt and ends without it; its package does not name util-linux.
        for package in ("util-linux", "which", "tar", "gzip", "xz", "file", "procps-ng", "xkeyboard-config"):
            self.assertIn(package, closure.RPM_BASE)

    def test_a_simulation_lists_what_would_change(self):
        text = ("Inst libssl3 [3.0.16-1~deb12u1] (3.0.18-1~deb12u2 Debian-Security:12/stable-security [amd64])\n"
                "Inst newpkg (1.0-1 Debian:12.13/stable [amd64])\nConf libssl3 (3.0.18-1~deb12u2 Debian [amd64])\n")
        self.assertEqual(closure.parse_simulation(text), [["libssl3", "3.0.16-1~deb12u1", "3.0.18-1~deb12u2"],
                                                         ["newpkg", "", "1.0-1"]])

    def test_lock_difference(self):
        old = [["a", "1", "amd64"], ["b", "1", "amd64"], ["c", "1", "all"]]
        new = [["a", "2", "amd64"], ["c", "1", "all"], ["d", "1", "amd64"]]
        difference = closure.lock_difference(old, new)
        self.assertEqual(difference["changed"], [["a", "amd64", "1", "2"]])
        self.assertEqual(difference["added"], [["d", "amd64", "1"]])
        self.assertEqual(difference["removed"], [["b", "amd64", "1"]])


class AddedRepositories(unittest.TestCase):
    def test_a_source_the_package_added_is_recorded_and_can_be_put_back(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "root"
            (root / "etc/apt/sources.list.d").mkdir(parents=True)
            (root / "usr/share/keyrings").mkdir(parents=True)
            (root / "usr/share/keyrings/debian-archive-keyring.gpg").write_bytes(b"distribution")
            before = closure.snapshot_files(root, closure.DEB_SOURCE_PATHS)
            (root / "etc/apt/sources.list.d/vendor.list").write_text("deb [arch=amd64] https://vendor.example/apt stable main\n")
            (root / "usr/share/keyrings/vendor.gpg").write_bytes(b"\x99key")
            added = closure.added_repositories(root, before, closure.DEB_SOURCE_PATHS)
            self.assertEqual(sorted(entry["path"] for entry in added),
                             ["etc/apt/sources.list.d/vendor.list", "usr/share/keyrings/vendor.gpg"])
            again = Path(folder) / "again"
            closure.restore_repositories(added + [{"path": "../escape", "sha256": "", "base64": "eA=="}], again)
            self.assertEqual((again / "usr/share/keyrings/vendor.gpg").read_bytes(), b"\x99key")
            self.assertFalse((Path(folder) / "escape").exists())

    def test_a_recorded_source_becomes_the_update_source(self):
        record = {"id": "vendor-app", "format": "deb", "userland": "debian-12", "architecture": "x86_64",
                  "origin": {"package": "vendor-app", "sha256": "ab", "file": "vendor-app.deb",
                             "added_repositories": [{"path": "etc/apt/sources.list.d/vendor.list", "sha256": "", "base64": ""}]}}
        self.assertTrue(closure.spec_from_record(record, "/kept.deb").from_repository)
        record["origin"]["added_repositories"] = []
        spec = closure.spec_from_record(record, "/kept.deb")
        self.assertFalse(spec.from_repository)
        self.assertEqual(spec.package_file, "/kept.deb")


class Cleaning(unittest.TestCase):
    def test_build_leftovers_do_not_reach_the_commit(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for relative in ("usr/sbin/policy-rc.d", "etc/resolv.conf", "etc/machine-id", "tmp/x", "run/lock/y",
                             "var/lib/apt/lists/deb.debian.org_dists", "var/cache/apt/archives/a.deb", "usr/bin/app",
                             closure.DPKG_BUILD_PATH, "var/lib/dpkg/status"):
                (root / relative).parent.mkdir(parents=True, exist_ok=True)
                (root / relative).write_text("x")
            closure._clean_tree(root)
            left = sorted(str(path.relative_to(root)) for path in root.rglob("*") if path.is_file())
            self.assertEqual(left, ["usr/bin/app", "var/lib/dpkg/status"])
            self.assertTrue((root / "tmp").is_dir() and (root / "run").is_dir())


class Readable(unittest.TestCase):
    def test_files_the_owner_could_not_read_get_owner_read_and_are_listed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "etc").mkdir()
            (root / "etc/shadow").write_text("root:*:::::::\n")
            (root / "etc/shadow").chmod(0)
            (root / "etc/passwd").write_text("root:x:0:0::/root:/bin/sh\n")
            (root / "etc/passwd").chmod(0o644)
            (root / "var/private").mkdir(parents=True)
            (root / "var/private").chmod(0o050)
            try:
                self.assertEqual(closure._make_readable(root), ["etc/shadow", "var/private"])
                self.assertEqual((root / "etc/shadow").stat().st_mode & 0o777, 0o400)
                self.assertEqual((root / "etc/passwd").stat().st_mode & 0o777, 0o644)
                self.assertEqual((root / "var/private").stat().st_mode & 0o777, 0o750)
                self.assertEqual(closure._make_readable(root), [])
            finally:
                (root / "var/private").chmod(0o755)


if __name__ == "__main__":
    unittest.main()
