# SPDX-License-Identifier: Apache-2.0
"""Universal Clipboard: the newest copy reaches the account's other computers and
handhelds end-to-end encrypted for two minutes; never a TV, never a secret."""
import os
import pickle
import time
import unittest
import uuid
from unittest import mock

from test_sync import Base

from luma_connect_sync import clipboard

CANARY = "luma-clipboard-canary-" + uuid.uuid4().hex
TEXT = "text/plain;charset=utf-8"


class Clipboard(Base):
    def setUp(self) -> None:
        super().setUp()
        self.a, self.b, self.tv = (self.device(n) for n in ("Dell", "Surface", "Living room"))
        self.tv.account.device_class = "tv"
        pending = self.a.account.begin_setup()
        self.a.account.finish_setup(pending, {i: pending.words[i - 1] for i in pending.check})
        self.joined(self.a, self.b)
        self.joined(self.a, self.tv)
        self.on = {}
        for d in (self.a, self.b, self.tv):
            d.account.refresh()
            d.clip = clipboard.Clipboard(d.engine, d.account, d.local, d.hub.device,
                                         lambda d=d: d.account.state()["devices"], enabled=lambda d=d: self.on.get(d.name, True))
        os.environ["XDG_CACHE_HOME"] = str(self.root / "cache")

    def copy(self, d, items, **kw):
        return d.clip.publish(items, **kw)

    def arrive(self, d):
        return d.clip.refresh()

    def test_text_reaches_the_other_device(self) -> None:
        started = time.time()
        self.assertEqual(self.copy(self.a, {TEXT: CANARY.encode(), "application/x-private": b"x"}), "published")
        offer = self.arrive(self.b)
        self.assertIsNotNone(offer)
        self.assertEqual(offer["device"], self.a.hub.device)
        self.assertLessEqual(offer["expires"], started + clipboard.TTL + 1)
        content = self.b.clip.take(offer["id"])
        self.assertEqual(content["items"], {TEXT: CANARY.encode()}, "only carried formats")
        self.assertIsNone(self.arrive(self.b), "announced once")

    def test_never_a_tv(self) -> None:
        self.copy(self.a, {TEXT: CANARY.encode()})
        self.assertIsNone(self.arrive(self.tv))
        self.assertEqual(self.copy(self.tv, {TEXT: b"from the tv"}), "off")

    def test_secrets_stay_here(self) -> None:
        self.copy(self.a, {TEXT: b"an older copy"})
        self.assertIsNotNone(self.arrive(self.b))
        for kw in ({"mimetypes": [TEXT, "x-kde-passwordManagerHint"]},
                   {"mimetypes": [TEXT, "application/x-gtk-text-buffer-sensitive"]},
                   {"app": "org.keepassxc.KeePassXC.desktop"},
                   {"app": "com.bitwarden.desktop"}):
            self.assertEqual(self.copy(self.a, {TEXT: CANARY.encode()}, **kw), "kept", kw)
            self.b.clip.fetch()
            self.assertIsNone(self.b.clip.offer(), "the older copy is withdrawn, the secret never sent")

    def test_nothing_readable_on_the_hub(self) -> None:
        self.need_fake()
        self.copy(self.a, {TEXT: CANARY.encode(), "image/png": b"\x89PNG" + CANARY.encode() * 40000})
        stored = pickle.dumps(self.fake.accounts)
        self.assertNotIn(CANARY.encode(), stored)
        self.assertNotIn(b"text/plain", stored)

    def test_a_newer_local_copy_wins(self) -> None:
        self.copy(self.a, {TEXT: b"from the dell"})
        self.b.clip.copied_here(int(time.time() * 1000) + 5)
        self.assertIsNone(self.arrive(self.b))
        self.copy(self.a, {TEXT: b"newer on the dell"}, copied=int(time.time() * 1000) + 10)
        self.assertIsNotNone(self.arrive(self.b))

    def test_expires_after_two_minutes(self) -> None:
        self.copy(self.a, {TEXT: CANARY.encode()})
        with mock.patch("time.time", return_value=time.time() + clipboard.TTL + 1):
            self.assertIsNone(self.arrive(self.b))
            self.a.clip.tidy()
        self.b.clip.fetch()
        self.assertEqual(self.b.engine.get(clipboard.ZONE, self.a.hub.device)[1], None, "the writer deleted it")

    def test_large_image_in_pieces(self) -> None:
        image = os.urandom(clipboard.PIECE + 100_000)
        self.copy(self.a, {"image/png": image})
        offer = self.arrive(self.b)
        self.assertEqual(self.b.clip.take(offer["id"])["items"]["image/png"], image)
        self.assertEqual(self.copy(self.a, {"image/png": b"\0" * (clipboard.MAX_TOTAL + 1)}), "too_large")
        self.b.clip.fetch()
        self.assertIsNone(self.b.clip.offer())

    def test_files(self) -> None:
        folder = self.root / "files"
        folder.mkdir()
        (folder / "notes ä.txt").write_bytes(CANARY.encode())
        (folder / "sub").mkdir()
        listing = f"copy\n{(folder / 'notes ä.txt').as_uri()}\n{(folder / 'sub').as_uri()}".encode()
        self.copy(self.a, {"x-special/gnome-copied-files": listing, "text/uri-list": b"ignored"})
        content = self.b.clip.take(self.arrive(self.b)["id"])
        uris = content["items"]["text/uri-list"].decode().split()
        self.assertEqual(len(uris), 1, "folders stay")
        path = clipboard.file_paths(content["items"]["x-special/gnome-copied-files"])[0]
        self.assertEqual(path.read_bytes(), CANARY.encode())
        self.assertEqual(path.name, "notes ä.txt")
        self.assertTrue(str(path).startswith(str(self.root / "cache")))

    def test_switch_off(self) -> None:
        self.on["Surface"] = False
        self.copy(self.a, {TEXT: b"x"})
        self.assertIsNone(self.arrive(self.b))
        self.on["Dell"] = False
        self.assertEqual(self.copy(self.a, {TEXT: b"y"}), "off")

    def test_secret_hints(self) -> None:
        self.assertTrue(clipboard.secret_types(["x-kde-passwordManagerHint"]))
        self.assertTrue(clipboard.secret_types(["org.nspasteboard.ConcealedType"]))
        self.assertFalse(clipboard.secret_types([TEXT, "text/html", "image/png"]))
        self.assertTrue(clipboard.password_app("org.gnome.World.Secrets"))
        self.assertFalse(clipboard.password_app("org.gnome.TextEditor"))


if __name__ == "__main__":
    unittest.main()
