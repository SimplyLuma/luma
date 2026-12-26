#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0

"""Exercise the real GTK/GStreamer video viewer with a generated fixture."""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import tempfile
import time

from gi.repository import GLib

from prairie_apps.photos import PhotosApplication, PhotosWindow
from prairie_apps.photos_backend import PhotoLibrary


def settle(seconds: float = 0.8) -> None:
    context = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while context.pending():
            context.iteration(False)
        time.sleep(0.005)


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
            video = dialog.get_child().get_content()
            stream = video.get_media_stream()
            assert stream is not None
            assert not stream.get_playing()
            stream.set_muted(True)
            stream.play()
            deadline = time.monotonic() + 5
            while stream.get_timestamp() <= 0 and time.monotonic() < deadline:
                assert not stream.get_error(), stream.get_error()
                settle(0.05)
            assert stream.get_timestamp() > 0
            if path == fixture:
                stream.pause()
                assert not stream.get_playing()
                dialog.close()
            else:
                assert window._go_back()
            settle()
            assert window.get_visible_dialog() is None
            assert video.get_media_stream() is None
            assert not stream.get_playing()
        assert len(library.assets()) == 1
        window.close()
        settle(0.1)
    print("photos-video-runtime-smoke: gstreamer playback ready")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
