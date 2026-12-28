"""Photos when the account's photo storage is full: what is new stays here and is said; what others sent still arrives."""
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prairie_apps import connect_photos
from prairie_apps.connect_photos import PhotoSyncError, sync_photos
from prairie_apps.connect_sync import HubResponseError


class Hub:
    def __init__(self, room):
        self.room, self.stored, self.listed, self.puts, self.manifests, self.refuse = room, {}, {}, 0, 0, set()

    def get_json(self, url, *, token=""):
        return {"items": [self.listed[sha] for sha in self.stored]}

    def post_json(self, url, body, *, token=""):
        self.manifests += 1
        self.listed.update({item["sha256"]: item for item in body["items"]})
        return {"missing": [item["sha256"] for item in body["items"] if item["sha256"] not in self.stored]}

    def put_file(self, url, path, size, *, token=""):
        self.puts += 1
        sha = url.rsplit("/", 1)[1]
        if sha in self.refuse:
            raise HubResponseError(415, "Unsupported Media Type")
        if len(self.stored) >= self.room:
            raise HubResponseError(507, "Insufficient Storage")
        self.stored[sha] = Path(path).read_bytes()

    def download(self, url, destination, *, token=""):
        Path(destination).write_bytes(self.stored[url.rsplit("/", 1)[1]])


class FullTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home, self.state, self.hub, self.number = Path(folder.name), {}, Hub(3), 0
        (self.home / "Pictures").mkdir()
        self.env = {"HOME": str(self.home), "XDG_DATA_HOME": str(self.home / "data"), "XDG_PICTURES_DIR": str(self.home / "Pictures")}

    def photo(self, folder=None):
        self.number += 1
        data = bytes.fromhex("89504e470d0a1a0a") + f"picture {self.number}".encode() * 20
        if folder is None:
            (self.home / "Pictures" / f"{self.number}.png").write_bytes(data)
        return hashlib.sha256(data).hexdigest(), data

    def round(self, changed=False):
        return sync_photos(address="https://hub.test", token="t", device_id="d", http=self.hub, state=self.state, scope="s",
                           environment=self.env, remote_changed=changed)

    def test_said_not_asked_again_at_once_and_the_rest_goes_on(self):
        for _photo in range(50):
            self.photo()
        with self.assertRaisesRegex(PhotoSyncError, "storage is full. 47 photos stay on this device only"):
            self.round()
        self.assertEqual((self.hub.puts, self.hub.manifests), (4, 1))
        sha, data = self.photo("elsewhere")
        self.hub.stored[sha] = data
        self.hub.listed[sha] = {"sha256": sha, "name": "theirs.png", "size": len(data), "mime": "image/png", "taken_at": "2026-12-01T10:00:00Z"}
        for _round in range(5):
            with self.assertRaises(PhotoSyncError):
                self.round(changed=True)
        self.assertEqual(self.hub.puts, 4)
        self.assertLessEqual(self.hub.manifests, 2)         # once more: the photo that came is this device's too
        self.assertTrue(any(path.read_bytes() == data for path in (self.home / "Pictures").rglob("*.png")))
        self.hub.room = 100
        with mock.patch.object(connect_photos.time, "time", lambda now=connect_photos.time.time: now() + 3 * 3600):
            self.assertIn("uploaded 47", self.round())
        self.assertIn("photos:", self.round())
        self.assertEqual(len(self.hub.stored), 51)

    def test_one_that_cant_sync_doesnt_stop_the_others(self):
        first, _data = self.photo()
        self.hub.refuse.add(first)
        self.photo()
        self.photo()
        line = self.round()
        self.assertIn("uploaded 2", line)
        self.assertIn("1 can’t sync", line)


if __name__ == "__main__":
    unittest.main()
