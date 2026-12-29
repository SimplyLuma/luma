# SPDX-License-Identifier: Apache-2.0
"""Books and songs that were in a library before its app became a Flatpak open again
(library_access): folders given read-only, and what the library says about its files."""
import os
import shutil
import sys
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

SRC = Path(__file__).resolve().parents[2]
for name in ("luma-leaf", "luma-tide"):
    sys.path.insert(0, str(SRC / name))

from luma_installer import app_data_migration, flatpak_guard, flatpak_permissions, flatpak_places, library_access
from luma_installer.library_access import LEAF, PHOTOS, TIDE
from luma_leaf.store import Library
from luma_tide.indexer import LibraryIndexer
from luma_tide.model import LibraryStore

METADATA = {LEAF: "filesystems=xdg-run/speech-dispatcher;", TIDE: "", PHOTOS: "filesystems=xdg-pictures:create;xdg-data/luma-photos:create;"}


class Home:
    """A home folder with old libraries, made by the apps' own code, and a drive."""

    def __enter__(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name).resolve()
        self.home, self.media = root / "home/u", root / "media"
        for path in (self.home, self.media / "u/STICK", root / "run"):
            path.mkdir(parents=True)
        for app, text in METADATA.items():
            deployed = self.home / ".local/share/flatpak/app" / app / "current/active"
            deployed.mkdir(parents=True)
            (deployed / "metadata").write_text(f"[Application]\nname={app}\n[Context]\n{text}\n")
        self.patches = [
            mock.patch.dict(os.environ, {"HOME": str(self.home), "XDG_RUNTIME_DIR": str(root / "run"),
                                         "XDG_DATA_HOME": "", "XDG_CONFIG_HOME": "", "XDG_CACHE_HOME": ""}),
            mock.patch.object(flatpak_places, "_SYSTEM_FOLDERS", ("/usr", "/etc", "/run", str(root / "run"))),
            mock.patch.object(library_access, "running", lambda app: False),
            mock.patch("luma_installer.first_party.is_first_party", lambda app, **_: app in METADATA),
            mock.patch.object(flatpak_guard, "luma_origin", lambda app, *_: app in METADATA),
            mock.patch.object(flatpak_guard, "permissions", self.permissions)]
        for patch in self.patches:
            patch.start()
        for name in ("XDG_DATA_HOME", "XDG_CACHE_HOME"):
            os.environ.pop(name)
        flatpak_guard.ensure_user_dirs()
        return self

    def __exit__(self, *_):
        for patch in reversed(self.patches):
            patch.stop()
        self.directory.cleanup()

    def permissions(self, app, _installation, **_):
        text = METADATA[app.split("/")[1]] if "/" in app else METADATA[app]
        parser = flatpak_permissions._keyfile(f"[Application]\nname={app}\n[Context]\n{text}\n")
        lines = [item for item in self.lines(app) if not item.startswith("!")]
        own = parser.get("Context", "filesystems", fallback="")
        parser.set("Context", "filesystems", own + "".join(f"{item};" for item in lines))
        return parser

    def lines(self, app):
        return flatpak_permissions._items(flatpak_permissions._read(self.home / ".local/share/flatpak/overrides" / app), "filesystems")

    def guard(self, app=LEAF):
        flatpak_guard.guard_application(app, ["user"], declared=flatpak_permissions.deployed_filesystems(app),
                                        runner=mock.Mock(return_value=mock.Mock(returncode=0, stderr="")))
        return [item for item in self.lines(app) if item.endswith(":ro")]

    def books(self, *paths, old=True, missing=False):
        library = Library((self.home / (".local/share/leaf" if old else f".var/app/{LEAF}/data/leaf")) / "library.sqlite3")
        for path in map(Path, paths):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("a book")
            cover = self.home / ".cache/leaf/covers" / f"{path.stem}.jpg"
            cover.parent.mkdir(parents=True, exist_ok=True)
            cover.write_text(path.stem)
            library.upsert_book(id=path.stem, title=path.stem, authors=[], language="en", identifier="", path=str(path),
                                cover=str(cover), stats=None)
            library.set_position(path.stem, "epubcfi(/6/2)", device="d")
        if missing:
            library.mark_missing({path.stem for path in map(Path, paths)})
        return library

    def app_library(self):
        return Library(self.home / f".var/app/{LEAF}/data/leaf/library.sqlite3")


class Folders(unittest.TestCase):
    def test_home_folder_behind_a_link(self):
        """/home is a link to /var/home here, and libraries hold either spelling."""
        with Home() as h:
            link = h.home.parents[1] / "h"
            link.symlink_to(h.home.parent)
            spelled = link / "u"
            closed = (*flatpak_places._SYSTEM_FOLDERS, str(link))
            with mock.patch.dict(os.environ, {"HOME": str(spelled)}), \
                    mock.patch.object(flatpak_places, "_SYSTEM_FOLDERS", closed):
                h.books(spelled / "Downloads/a.epub", h.home / "Novels/b.epub", spelled / "c.epub", missing=True)
                self.assertEqual(["~/Books:ro", "~/Downloads:ro", "~/Novels:ro", "~/c.epub:ro"], h.guard())

    def test_exactly_where_the_books_are(self):
        with Home() as here:
            here.books(here.home / "Books/a.epub", here.home / "Books/sub/b.epub", here.home / "Downloads/c.epub",
                       here.home / "Documents/Bücher; ä:ö/d.epub", here.media / "disk/e.epub")
            given = here.guard()
            self.assertEqual(given[0], "~/Books:ro")
            self.assertEqual({flatpak_permissions._real(item) for item in given},
                             {str(here.home / "Books"), str(here.home / "Downloads"), str(here.home / "Documents/Bücher; ä:ö"),
                              str(here.media / "disk")})

    def test_never_the_home_folder_nor_a_hidden_or_closed_one(self):
        with Home() as here:
            here.books(here.home / "a.epub", here.home / ".local/share/b.epub", here.home / ".ssh/c.epub",
                       here.home / ".config/d.epub")
            self.assertEqual(here.guard(), ["~/Books:ro", "~/.config/d.epub:ro", "~/.local/share/b.epub:ro", "~/a.epub:ro"])

    def test_a_drive_is_given_with_the_folder_drives_are_mounted_in(self):
        with Home():
            judge = library_access._Judge(LEAF, [], [], [])
            self.assertEqual(judge.drive(judge.media + "/STICK/Books/deep"), judge.media)
            self.assertEqual(judge.drive("/mnt/data/Books"), "/mnt/data/Books")
            self.assertFalse(judge.folder("/run/media"))
            self.assertFalse(judge.folder("/run/user/1000/doc/abc"))

    def test_taken_away_stays_away_until_it_is_given_back(self):
        with Home() as here:
            here.books(here.home / "Downloads/c.epub")
            self.assertIn("~/Downloads:ro", here.guard())
            self.assertEqual(library_access.folders(LEAF), ["Books", "Downloads"])
            self.assertTrue(library_access.choose(LEAF, "Downloads", False))
            self.assertEqual((here.guard(), here.guard()), (["~/Books:ro"],) * 2)
            self.assertTrue(library_access.choose(LEAF, "Downloads", True))
            self.assertIn("~/Downloads:ro", here.guard())
            self.assertFalse(library_access.choose(LEAF, "Pictures", False))
            library_access.close(LEAF)
            self.assertEqual((here.guard(), here.guard(), library_access.folders(LEAF)), ([], [], []))
            self.assertTrue(library_access.choose(LEAF, "Books", True))
            self.assertEqual((here.guard(), library_access.folders(LEAF)), (["~/Books:ro"], ["Books"]))

    def test_a_line_removed_with_another_tool_stays_away(self):
        with Home() as here:
            here.books(here.home / "Downloads/c.epub")
            here.guard()
            override = here.home / ".local/share/flatpak/overrides" / LEAF
            override.write_text("[Context]\nfilesystems=~/Books:ro;\n")
            self.assertEqual(here.guard(), ["~/Books:ro"])

    def test_not_again_as_a_wider_folder(self):
        with Home() as here:
            here.books(*[here.home / f"Documents/{n}/b{n}.epub" for n in range(5)])
            here.guard()
            library_access.choose(LEAF, "Documents/3", False)
            here.books(*[here.home / f"Documents/{n}/b{n}.epub" for n in range(60)])
            given = {flatpak_permissions._real(item) for item in here.guard()}
            self.assertNotIn(str(here.home / "Documents"), given)
            self.assertNotIn(str(here.home / "Documents/3"), given)

    def test_goes_when_no_book_is_there_any_more_and_stays_while_the_library_is_busy(self):
        with Home() as here:
            library = here.books(here.home / "Downloads/c.epub")
            before = here.guard()
            with mock.patch.object(library_access, "_named", side_effect=OSError("busy")):
                self.assertEqual(here.guard(), before)
            with library.db:
                library.db.execute("DELETE FROM books")
            self.assertEqual(here.guard(), ["~/Books:ro"])

    def test_what_the_person_or_the_package_gives_is_not_narrowed(self):
        with Home() as here:
            here.books(here.home / "Downloads/sub/c.epub")
            override = here.home / ".local/share/flatpak/overrides" / LEAF
            override.parent.mkdir(parents=True)
            override.write_text("[Context]\nfilesystems=~/Downloads;\n")
            self.assertEqual(here.guard(), ["~/Books:ro"])
            self.assertIn("~/Downloads", here.lines(LEAF))

    def test_five_thousand_books_in_their_own_folders(self):
        with Home() as here:
            library = here.books()
            with library.db:
                library.db.executemany("INSERT INTO books(id,title,path,added_at) VALUES(?,?,?,0)", [
                    (str(n), "t", f"{here.home}/Documents/Calibre/Author {n % 700}/Book {n}/b.epub") for n in range(5000)])
            began = time.monotonic()
            self.assertEqual(library_access.wanted(LEAF), ["~/Books:ro", "~/Documents/Calibre:ro"])
            self.assertLess(time.monotonic() - began, 5)

    def test_music(self):
        with Home() as here:
            store = LibraryStore(here.home / ".local/share/luma-tide/library.db")
            for path in (here.home / "Music", here.home / "Downloads/songs", here.home, here.media / "disk/Musik ö"):
                store.add_source("x", "local-folder", path, local=True)
            store.add_source("s", "subsonic", "https://music.example.com", local=False)
            self.assertEqual({flatpak_permissions._real(item) for item in here.guard(TIDE)},
                             {str(here.home / "Music"), str(here.home / "Downloads/songs"), str(here.media / "disk/Musik ö")})
            (here.home / ".config/user-dirs.dirs").write_text('XDG_MUSIC_DIR="$HOME/"\n')
            self.assertEqual(len(here.guard(TIDE)), 3)  # ~/Music as a folder of the library

    def test_photos_outside_pictures(self):
        import sqlite3
        with Home() as here:
            path = here.home / ".local/share/luma-photos/library.sqlite3"
            path.parent.mkdir(parents=True)
            with sqlite3.connect(path) as database:
                database.execute("CREATE TABLE sources(id, root_uri)")
                database.executemany("INSERT INTO sources VALUES(?,?)", [
                    (n, folder.as_uri()) for n, folder in enumerate((here.home / "Pictures", here.home / "Pictures/In", here.home / "Scans"))])
            self.assertEqual(here.guard(PHOTOS), ["~/Scans:ro"])


class Libraries(unittest.TestCase):
    def test_books_marked_gone_come_back_with_their_place_and_cover(self):
        with Home() as here:
            here.books(here.home / "Books/a.epub", here.home / "Downloads/c.epub", here.home / "Videos/gone.epub", old=False, missing=True)
            (here.home / "Videos/gone.epub").unlink()
            here.guard()
            books = {book.id: book for book in here.app_library().books()}
            self.assertEqual({key: book.on_device for key, book in books.items()}, {"a": True, "c": True, "gone": False})
            self.assertEqual(books["c"].position, "epubcfi(/6/2)")
            for book in books.values():
                self.assertTrue(book.cover.startswith(f"{here.home}/.var/app/{LEAF}/cache/leaf/covers/"))
                self.assertEqual(Path(book.cover).read_text(), book.id)
            self.assertTrue((here.home / ".cache/leaf/covers/a.jpg").exists())  # the old copy keeps its own

    def test_a_folder_taken_away_or_an_open_window_leaves_them_as_they_are(self):
        with Home() as here:
            here.books(here.home / "Downloads/c.epub", old=False, missing=True)
            with mock.patch.object(library_access, "running", lambda app: True):
                here.guard()
                self.assertFalse(here.app_library().book("c").on_device)
            library_access.choose(LEAF, "Downloads", False)
            here.guard()
            self.assertFalse(here.app_library().book("c").on_device)

    def test_the_first_start_has_folders_before_the_import(self):
        with Home() as here:
            here.books(here.home / "Downloads/c.epub")
            self.assertIn("~/Downloads:ro", here.guard())
            app_data_migration.migrate(LEAF)
            library_access.prepared(LEAF)
            self.assertTrue(here.app_library().book("c").on_device)
            self.assertIn("~/Downloads:ro", here.guard())

    def test_a_server_book_from_the_old_cache_is_fetched_again(self):
        with Home() as here:
            library = here.books(old=False)
            library.upsert_book(id="s", title="s", authors=[], language="en", identifier="", source="calibre", remote_url="https://x/s",
                                path=str(here.home / ".cache/leaf/stream/s.epub"), cover=None, stats=None)
            library_access.repair(LEAF)
            self.assertFalse(here.app_library().book("s").on_device)

    def test_songs_play_with_covers_downloads_and_playlists(self):
        with Home() as here:
            store = LibraryStore(here.home / ".local/share/luma-tide/library.db")
            song = here.home / "Downloads/songs/ä b.wav"
            song.parent.mkdir(parents=True)
            with wave.open(str(song), "w") as file:
                file.setparams((1, 2, 8000, 0, "NONE", "")); file.writeframes(bytes(1600))
            source = store.add_source("songs", "local-folder", song.parent, local=True)
            art, offline = here.home / ".cache/luma-tide/artwork/x y.jpg", here.home / ".local/share/luma-tide/offline/o.wav"
            for path in (art, offline):
                path.parent.mkdir(parents=True, exist_ok=True); path.write_text("x")
            indexer = LibraryIndexer(store)
            indexer.scan_async(source.id).result(); indexer.close()
            copy, track = store._connection.execute("SELECT id, track_id FROM copies").fetchone()
            store.set_playlist_tracks(store.create_playlist("Mine"), [track])
            with store.transaction() as database:
                database.execute("UPDATE copies SET artwork_uri=?", (art.as_uri(),))
                database.execute("INSERT INTO offline_items VALUES(?,'complete',?,1,NULL,1,1)", (copy, str(offline)))
            app_data_migration.migrate(TIDE)
            # As it was started without the folders: offline, and the songs gone.
            with LibraryStore(here.home / f".var/app/{TIDE}/data/luma-tide/library.db").transaction() as database:
                database.execute("UPDATE sources SET state='offline'")
                database.execute("UPDATE copies SET availability='unavailable'")
            here.guard(TIDE)
            library_access.prepared(TIDE)
            shutil.rmtree(here.home / ".cache"); shutil.rmtree(here.home / ".local/share/luma-tide")
            own = LibraryStore(here.home / f".var/app/{TIDE}/data/luma-tide/library.db")
            art, offline = own._connection.execute(
                "SELECT artwork_uri, path FROM copies JOIN offline_items ON copy_id=copies.id").fetchone()
            self.assertTrue(Path(library_access._local(art)).is_file() and Path(offline).is_file())
            self.assertEqual({("online", "available")}, {tuple(row) for row in own._connection.execute(
                "SELECT state, availability FROM copies JOIN sources ON sources.id=source_id")})
            indexer = LibraryIndexer(own)
            self.assertEqual(indexer.scan_async(source.id).result().unchanged, 1); indexer.close()
            self.assertEqual(own._connection.execute("SELECT COUNT(*) FROM playlist_items").fetchone()[0], 1)
            # Offline again (an older system in between, a drive that was away): put right at the next start.
            def state():
                return own._connection.execute(
                    "SELECT state, availability FROM copies JOIN sources ON sources.id=source_id").fetchone()[:]
            with own.transaction() as database:
                database.execute("UPDATE sources SET state='offline'")
                database.execute("UPDATE copies SET availability='unavailable'")
            library_access.refresh(TIDE)
            self.assertEqual(("offline", "unavailable"), tuple(state()))
            with mock.patch.object(library_access, "running", lambda app: True):  # (its own start is one)
                library_access.prepared(TIDE)
            self.assertEqual(("online", "available"), tuple(state()))


class Documents(unittest.TestCase):
    class Portal:
        """documents: identifier -> file; "end" is the end of the session."""
        def __init__(self, root):
            self.root, self.files, self.kept = str(root), {}, {}

        def __call__(self):
            return self

        def add(self, path, identifier):
            folder = Path(self.root, identifier)
            folder.mkdir(parents=True); (folder / Path(path).name).symlink_to(path)
            self.files[identifier] = str(path)
            return folder / Path(path).name

        def host(self, identifier):
            return self.files.get(identifier, "")

        def keep(self, path, app):
            assert app == LEAF
            for identifier, file in self.kept.items():
                if file == path and Path(self.root, identifier, Path(path).name).exists():
                    return identifier
            identifier = f"Kept_{len(self.kept)}"
            self.add(path, identifier); self.kept[identifier] = path
            return identifier

        def end(self, *broken):
            for identifier in [*self.files]:
                if identifier not in self.kept or identifier in broken:
                    shutil.rmtree(Path(self.root, identifier))
                    if identifier not in self.kept:
                        del self.files[identifier]

    def test_a_book_opened_from_filer_stays_after_the_session(self):
        with Home() as here:
            portal = self.Portal(here.home.parent.parent / "run/doc")
            book = here.home / "Desktop/new.epub"
            book.parent.mkdir(); book.write_text("a book")
            library = here.books(old=False)
            library.upsert_book(id="new", title="n", authors=[], language="en", identifier="", cover=None, stats=None,
                                path=str(portal.add(book, "Session-1")))
            path = lambda: here.app_library().book("new").path
            self.assertTrue(library_access._documents(LEAF, portal))
            portal.end()
            self.assertTrue(Path(path()).is_file())
            self.assertFalse(library_access._documents(LEAF, portal))  # nothing more to do
            portal.end("Kept_0")  # its drive came back with another number
            self.assertTrue(library_access._documents(LEAF, portal))
            self.assertTrue(Path(path()).is_file())
            self.assertEqual(here.guard(), ["~/Books:ro"])  # that file, not its folder


if __name__ == "__main__":
    unittest.main()
