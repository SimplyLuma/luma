#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0

"""Exercise the real GTK/GStreamer video viewer with a generated fixture."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import tempfile
import time

from gi.repository import GLib

from prairie_apps.photos import PhotosApplication, PhotosWindow
from prairie_apps.photos_backend import PhotoLibrary
from prairie_apps.photos_video import BROKEN, GONE


def settle(seconds: float = 0.8) -> None:
    context = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while context.pending():
            context.iteration(False)
        time.sleep(0.005)


def silent(pipeline) -> bool:
    state = pipeline.get_state(0).state
    return state == state.NULL


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("fixture", type=Path)
    args = parser.parse_args()
    if not args.fixture.is_file():
        raise FileNotFoundError(args.fixture)

    with tempfile.TemporaryDirectory(prefix="luma-photos-video-") as temporary:
        root = Path(temporary)
        pictures = root / "Pictures"
        pictures.mkdir()
        fixture = pictures / "Generated video.webm"
        shutil.copyfile(args.fixture, fixture)
        library = PhotoLibrary(root / "library.sqlite3")
        source = library.add_source(pictures)
        result = library.scan_source(source.id)
        assert result.added == 1
        record = library.assets()[0]
        assert record.is_video

        application = PhotosApplication()
        assert application.register(None)
        window = PhotosWindow(application, library=library)
        window.set_default_size(1024, 600)
        window.present()
        settle()
        external = root / "External.WEBM"
        shutil.copyfile(fixture, external)
        for path, width, height in ((fixture, 1024, 600), (external, 432, 480)):
            window.set_default_size(width, height)
            settle(0.35)
            if path == fixture:
                grid = next(child for child in window.photo_body if child.get_name() == "ph-grid")
                grid._activated(grid._model.get_item(0), "replace")
            else:
                window.request_open_path(path)
            settle()
            dialog = window.get_visible_dialog()
            assert dialog is not None and dialog.get_title() == path.name
            player = dialog.player
            assert player is not None, dialog.message.get_label()
            assert not player.playing
            player.set_volume(0)
            dialog.transport.toggle_play()
            deadline = time.monotonic() + 5
            while player.position <= 0 and time.monotonic() < deadline:
                assert dialog.player is player, dialog.message.get_label()
                settle(0.05)
            assert player.position > 0
            pipeline = player.bin
            if path == fixture:
                dialog.transport.toggle_play()
                assert not player.playing
                dialog.close()
            else:
                assert window._go_back()
            settle()
            assert window.get_visible_dialog() is None
            assert dialog.player is None and dialog.picture.get_paintable() is None
            assert silent(pipeline)
        assert len(library.assets()) == 1

        # A file that is no video says so; none of these may reach the player.
        bad = root / "bad"
        bad.mkdir()
        (bad / "empty.mp4").touch()
        (bad / "folder.mp4").mkdir()
        (bad / "playlist.mp4").write_text("#EXTM3U\nhttp://127.0.0.1:9/clip.ts\n")
        os.mkfifo(bad / "pipe.mp4")
        for name, words in (("empty.mp4", BROKEN), ("playlist.mp4", BROKEN), ("folder.mp4", GONE),
                            ("pipe.mp4", GONE), ("missing.mp4", GONE)):
            window.request_open_path(bad / name)
            settle(0.3)
            dialog = window.get_visible_dialog()
            assert dialog.player is None, name
            assert dialog.message.get_visible() and dialog.message.get_label() == words, name
            dialog.close()
            settle(0.4)
        # Damaged after a good start: the player finds out, and the person is told.
        (bad / "damaged.webm").write_bytes(fixture.read_bytes()[:40] + bytes(range(256)) * 200)
        window.request_open_path(bad / "damaged.webm")
        dialog = window.get_visible_dialog()
        deadline = time.monotonic() + 10
        while not dialog.message.get_visible() and time.monotonic() < deadline:
            settle(0.1)
        assert dialog.message.get_label() == BROKEN and dialog.player is None

        # The next video ends the one that plays; closing the window ends that one.
        def playing(path):
            window.request_open_path(path)
            dialog = window.get_visible_dialog()
            assert not dialog.player.playing
            dialog.player.set_volume(0)
            dialog.transport.toggle_play()
            settle(0.5)
            assert dialog.player.playing
            return dialog.player.bin

        first = playing(external)
        second = playing(fixture)
        assert silent(first) and not silent(second)
        window.close()
        settle(0.3)
        assert silent(second)
    print("photos-video-runtime-smoke: gstreamer playback ready")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
