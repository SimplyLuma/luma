# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""Media sessions on the GLib backend, with pyatv replaced by a scripted receiver (no bus, no network)."""

import asyncio
import json
import os
import sys
import time

import pytest

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND)

gi = pytest.importorskip("gi")
from gi.repository import GLib  # noqa: E402

TXT = {"deviceid": "02:00:00:00:00:01", "features": "0x7F8AD0,0x38BCB46", "flags": "0x244", "model": "QRQ70",
       "pi": "aaaaaaaa-0000-4000-8000-000000000001"}


class MemoryStore:
    def __init__(self):
        self.items = {}

    def save(self, key, value):
        self.items[key] = value

    def load(self, key):
        return self.items.get(key)

    def forget(self, key):
        self.items.pop(key, None)


class Receiver:
    """Stands in for luma_cast_airplay.atv: one PIN pairing, then /play."""

    PIN = "4821"

    def __init__(self, atv):
        self.atv = atv
        self.verified = []
        self.rates = []
        self.played = []

    async def verify(self, host, port, txt, credentials, timeout=10):
        self.verified.append(credentials)
        if credentials != "creds-1":
            raise self.atv.NeedsPairing("pair-verify refused")

    async def pair_with_pin(self, config, storage, ask_code, attempts):
        for attempt in range(attempts):
            if await ask_code(attempt > 0) == self.PIN:
                return "creds-1"
        raise self.atv.WrongCode(f"{attempts} wrong codes")

    def player(self):
        receiver = self

        class Player:
            def __init__(self, host, port, txt, credentials, on_status):
                self.on_status = on_status
                self.closed = asyncio.Event()

            async def play(self, url, position=0):
                receiver.played.append(url)
                self.on_status({"state": "playing", "position": 0, "duration": 60})
                await self.closed.wait()

            async def set_rate(self, rate):
                receiver.rates.append(rate)

            def close(self):
                self.closed.set()
        return Player


@pytest.fixture
def backend(monkeypatch):
    monkeypatch.setenv("LUMA_CAST_AIRPLAY_TESTING", "1")
    monkeypatch.setenv("LUMA_CAST_AIRPLAY_ENDPOINTS",
                       json.dumps([{"name": "Test TV", "address": "192.0.2.10", "port": 7000, "txt": TXT}]))
    import importlib

    from luma_cast_airplay import atv, dbus_service
    importlib.reload(dbus_service)
    monkeypatch.setattr(dbus_service, "MIRROR", False)
    fake = Receiver(atv)
    monkeypatch.setattr(atv, "verify", fake.verify)
    monkeypatch.setattr(atv, "pair_with_pin", fake.pair_with_pin)
    monkeypatch.setattr(atv, "MediaPlayer", fake.player())
    instance = dbus_service._make_classes()(GLib.MainLoop(), idle_exit=False)
    instance.credentials = MemoryStore()
    instance.fake = fake
    yield instance
    instance.aloop.call_soon_threadsafe(instance.aloop.stop)


def run_until(predicate, seconds=5):
    context = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < deadline, "timed out"
        context.iteration(False)
        time.sleep(0.005)


def connect(backend, options):
    events = []
    endpoint_id = next(iter(backend.endpoints))
    session = backend.connect(endpoint_id, options)
    session.observer = lambda event, *args: events.append((event, *args))
    return session, events


def test_pin_pairing_then_play_and_pause(backend):
    session, events = connect(backend, {"purpose": "media"})
    run_until(lambda: any(e[0] == "auth" for e in events))
    _, prompt_id, kind, details = next(e for e in events if e[0] == "auth")
    assert kind == "enter" and details["digits"] == 4
    session.on_submit_auth(prompt_id, {"code": "4821"})
    run_until(lambda: session.state == "connected")
    assert backend.credentials.load(session.endpoint_id) == "pyatv:creds-1"
    assert backend.fake.verified == ["creds-1"]

    session.on_load_media({"uri": "http://192.0.2.1/movie.mp4", "mime-type": "video/mp4", "title": "Movie"})
    run_until(lambda: session.state == "streaming")
    assert backend.fake.played == ["http://192.0.2.1/movie.mp4"]
    assert ("media-status", {"state": "playing", "position": 0, "duration": 60}) in events

    session.on_media_control("pause", {})
    run_until(lambda: backend.fake.rates == [0.0])
    session.on_stop()
    run_until(lambda: session.state == "ended")
    assert next(e for e in events if e[0] == "ended")[1] == ""


def test_stored_pairing_skips_the_code(backend):
    endpoint_id = next(iter(backend.endpoints))
    backend.credentials.save(endpoint_id, "pyatv:creds-1")
    session, events = connect(backend, {"purpose": "media"})
    run_until(lambda: session.state == "connected")
    assert not any(e[0] == "auth" for e in events)


def test_wrong_codes_end_with_code_rejected(backend):
    session, events = connect(backend, {"purpose": "media"})
    for _ in range(3):
        count = sum(e[0] == "auth" for e in events)
        run_until(lambda: sum(e[0] == "auth" for e in events) > count)
        session.on_submit_auth(session.prompt_id, {"code": "0000"})
    run_until(lambda: session.state == "ended")
    assert next(e for e in events if e[0] == "ended")[1] == "code-rejected"


def test_screen_sessions_are_gated(backend):
    session, events = connect(backend, {})
    run_until(lambda: session.state == "ended")
    assert next(e for e in events if e[0] == "ended")[1] == "unsupported-source"


def test_load_media_rejects_non_http(backend):
    from luma_cast_backend.service import DBusError

    endpoint_id = next(iter(backend.endpoints))
    backend.credentials.save(endpoint_id, "pyatv:creds-1")
    session, _events = connect(backend, {"purpose": "media"})
    run_until(lambda: session.state == "connected")
    with pytest.raises(DBusError):
        session.on_load_media({"uri": "file:///etc/passwd"})
