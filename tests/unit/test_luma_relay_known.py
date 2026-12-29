from __future__ import annotations

import gzip
import hashlib
import importlib.util
import io
import sqlite3
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src/luma-relay"))

from luma_relay import known  # noqa: E402

SPEC = importlib.util.spec_from_file_location("build_relay_known", ROOT / "scripts/packages/build-relay-known.py")
assert SPEC is not None and SPEC.loader is not None
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)

ONE, TWO, SHARED = (hashlib.sha256(name).hexdigest() for name in (b"one", b"two", b"shared"))


def manifest(package: str, body: str) -> str:
    return f"PackageIdentifier: {package}\nPackageVersion: 1.0\n{body}ManifestType: installer\n"


def archive(files: dict[str, str]) -> io.BytesIO:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as output:
        for name, text in files.items():
            entry = tarfile.TarInfo(f"winget-pkgs-master/manifests/{name}")
            entry.size = len(text.encode())
            output.addfile(entry, io.BytesIO(text.encode()))
    return io.BytesIO(gzip.compress(raw.getvalue()))


FILES = {
    "p/Painter/Ink/1.0/Painter.Ink.installer.yaml": manifest("Painter.Ink", f"""InstallerType: nullsoft
Dependencies:
  PackageDependencies:
  - PackageIdentifier: Microsoft.VCRedist.2015+.x64
  - PackageIdentifier: Someone.Else
Installers:
- Architecture: x64
  InstallerUrl: https://painter.example/ink.exe
  InstallerSha256: {ONE.upper()}
- Architecture: x86
  InstallerType: exe
  InstallerUrl: https://painter.example/ink86.exe
  InstallerSha256: {TWO}
  InstallerSwitches:
    Silent: --quiet --folder "C:\\Ink Folder"
"""),
    "p/Painter/Ink/1.0/Painter.Ink.locale.en-US.yaml":
        "PackageIdentifier: Painter.Ink\r\nPublisher: 'Painter & Sons'\r\nPackageName: Ink\r\n",
    "a/A/B/1.0/A.B.installer.yaml": manifest("A.B", f"InstallerType: inno\nInstallers:\n- Architecture: x86\n  InstallerSha256: {SHARED}\n"),
    "c/C/D/1.0/C.D.installer.yaml": manifest("C.D", f"InstallerType: inno\nInstallers:\n- Architecture: x86\n  InstallerSha256: {SHARED}\n"),
}


class KnownTest(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.folder / "known.db"

    def make(self, made: int = 5, path: Path | None = None, verdicts: dict[str, str] | None = None) -> dict[str, int]:
        return builder.build(archive(FILES), path or self.path, verdicts or {}, made)

    def test_a_known_installer_says_who_it_is_and_how_it_asks_nothing(self) -> None:
        self.assertEqual(self.make(), {"files": 2, "rows": 2, "packages": 1, "clashes": 1})
        found = known.lookup(ONE, files=(self.path,))
        assert found is not None
        self.assertEqual((found.package, found.name, found.publisher, found.kind), ("Painter.Ink", "Ink", "Painter & Sons", "nsis"))
        self.assertEqual(found.parts, ("vc14-x64",))
        self.assertEqual(known.quiet_arguments("", found), ("/S",))
        other = known.lookup(TWO, files=(self.path,))
        self.assertEqual(known.quiet_arguments("other", other), ("--quiet", "--folder", '"C:\\Ink Folder"'))

    def test_a_file_of_two_packages_or_of_nobody_is_left_to_its_headers(self) -> None:
        self.make()
        self.assertIsNone(known.lookup(SHARED, files=(self.path,)))
        self.assertIsNone(known.lookup("00" * 32, files=(self.path,)))
        self.assertEqual(known.quiet_arguments("inno")[0], "/VERYSILENT")
        self.assertEqual(known.quiet_arguments("installshield"), ())

    def test_the_newer_list_counts(self) -> None:
        update = self.folder / "update.db"
        self.make(5)
        self.make(9, update, {"Painter.Ink": "driver"})
        for files in ((self.path, update), (update, self.path)):
            found = known.lookup(ONE, files=files)
            assert found is not None
            self.assertEqual(found.obstacle, "driver")

    def test_a_missing_damaged_or_later_list_is_no_list(self) -> None:
        self.assertIsNone(known.lookup(ONE, files=(self.folder / "none.db",)))
        self.path.write_bytes(b"SQLite format 3\0" + b"\xff" * 5000)
        self.assertIsNone(known.lookup(ONE, files=(self.path,)))
        self.path.unlink()
        self.make()
        with sqlite3.connect(self.path) as database:
            database.execute("UPDATE about SET value='2' WHERE name='schema'")
        database.close()
        self.assertIsNone(known.lookup(ONE, files=(self.path,)))

    def test_same_input_same_file(self) -> None:
        self.make()
        first = self.path.read_bytes()
        self.make()
        self.assertEqual(self.path.read_bytes(), first)


if __name__ == "__main__":
    unittest.main()
