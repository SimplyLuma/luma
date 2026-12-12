# SPDX-License-Identifier: Apache-2.0
"""A launcher a package ships as a link to its own file elsewhere is still its launcher.

Discord's .deb does this. Read as "no launcher", it was taken for a command-line
program: the install stopped with a question nobody expects for a chat application.
"""
import io
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from luma_installer import package_access, placement

ENTRY = """[Desktop Entry]
Type=Application
Name=Chat
Exec=/usr/bin/chat %u
Categories=Network;InstantMessaging;
"""
LINK, REAL = "./usr/share/applications/chat.desktop", "./usr/share/chat/chat.desktop"


def archive(members):
    """A tar of (name, text) files and (name, None, target) links, in the order given."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, text, *target in members:
            info = tarfile.TarInfo(name)
            if target:
                info.type, info.linkname = tarfile.SYMTYPE, target[0]
                tar.addfile(info)
            else:
                data = text.encode()
                info.size, info.mode = len(data), 0o755 if "/bin/" in name else 0o644
                tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def cpio(members):
    out = b""
    for name, text, *target in [*members, ("TRAILER!!!", "")]:
        data, mode = (target[0].encode(), 0o120777) if target else (text.encode(), 0o100644)
        encoded = name.encode() + b"\0"
        part = b"070701" + b"".join(b"%08X" % value for value in (
            0, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(encoded), 0)) + encoded
        part += b"\0" * ((4 - len(part) % 4) % 4) + data
        out += part + b"\0" * ((4 - len(data) % 4) % 4)
    return out


def files(target="../chat/chat.desktop", *, link_first=True):
    pair = [(LINK, None, target), (REAL, ENTRY)]
    return [("./usr/bin/chat", "x"), *(pair if link_first else reversed(pair))]


class LinkedLauncher(unittest.TestCase):
    ways = [(target, first) for target in ("../chat/chat.desktop", "/usr/share/chat/chat.desktop")
            for first in (True, False)]

    def read_deb(self, members, read=placement.read_deb):
        fields = {"Package": "chat", "Version": "1", "Architecture": "amd64", "Section": "net"}

        def run(arguments):
            return subprocess.CompletedProcess(arguments, 0, fields.get(arguments[-1], "").encode(), b"")

        def popen(arguments, **_options):
            data = archive(members if "--fsys-tarfile" in arguments else [])
            return mock.Mock(stdout=io.BytesIO(data))
        with mock.patch.object(placement, "_run", run), mock.patch.object(placement.subprocess, "Popen", popen):
            return read(Path("chat.deb"))

    def test_a_deb_is_an_application_and_asks_nothing(self):
        for target, first in self.ways:
            with self.subTest(target=target, link_first=first):
                info = self.read_deb(files(target, link_first=first))
                self.assertTrue(placement.has_launcher(info))
                self.assertEqual([entry.path for entry in info.desktop], ["/usr/share/applications/chat.desktop"])
                # None is the route of an application: no outcome to choose, nothing to answer.
                self.assertIsNone(self.read_deb(files(target, link_first=first),
                                                lambda path: placement.for_file(path, "deb", store=True)))

    def test_an_rpm_payload(self):
        for target, first in self.ways:
            reader = placement._Reader()
            with self.subTest(target=target, link_first=first):
                for name, link, data in placement._cpio_members(io.BytesIO(cpio(files(target, link_first=first)))):
                    if data is not None:
                        (reader.linked.link if link else reader.linked.text)(name.lstrip("/"), data.decode())
                reader.read_linked()
                self.assertEqual([entry.path for entry in reader.desktop], ["/usr/share/applications/chat.desktop"])

    def test_its_categories_are_known_too(self):
        for target, first in self.ways:
            members = files(target, link_first=first)
            with self.subTest(target=target, link_first=first), tempfile.TemporaryDirectory() as folder:
                data = archive(members)
                deb = Path(folder) / "chat.deb"
                deb.write_bytes(b"!<arch>\n" + b"%-16s%-12d%-6d%-6d%-8s%-10d`\n" % (
                    b"data.tar.gz", 0, 0, 0, b"100644", len(data)) + data)
                self.assertEqual(list(package_access._from_deb(deb)["desktop"]), [LINK[2:]])
                with mock.patch.object(package_access.subprocess, "run",
                                       return_value=mock.Mock(stdout=cpio(members))):
                    self.assertEqual(package_access._from_rpm(Path("chat.rpm"))["desktop"], {LINK[2:]: ENTRY})

    def test_a_link_out_of_the_package_gives_nothing(self):
        self.assertFalse(placement.has_launcher(self.read_deb(files("/etc/passwd"))))
        self.assertFalse(placement.has_launcher(self.read_deb(files("../../../../../etc/chat.desktop"))))


if __name__ == "__main__":
    unittest.main()
