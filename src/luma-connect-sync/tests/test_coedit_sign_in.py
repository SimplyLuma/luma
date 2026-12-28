# SPDX-License-Identifier: Apache-2.0
"""A page, or the browser's tabs, open for live editing while this device signs in to another account: what is typed
from then on doesn't reach the first account's devices, what they type doesn't arrive here, and nothing that was still
waiting is written. The real service beside a stand-in socket to the relay."""
from __future__ import annotations

import json
import os
import threading
import time
import unittest
from unittest import mock

from harness import enrol_fake, make_device
from test_coedit import Devices

try:
    import gi
    gi.require_version("Soup", "3.0")
    from gi.repository import GLib, Soup
    from luma_connect_sync import coedit_service
except (ImportError, ValueError):
    GLib = None

from luma_connect_sync import coedit

TABS, NOTES = "com.rhyme.viola", "org.projectluma.Notes"


class Socket:
    """The relay's end of one connection."""

    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.state = Soup.WebsocketState.OPEN

    def get_state(self):
        return self.state

    def send_text(self, text: str) -> None:
        self.sent.append(json.loads(text))

    def close(self, *_args) -> None:
        self.state = Soup.WebsocketState.CLOSED


class Reply:
    def __init__(self) -> None:
        self.value = self.error = None

    def return_value(self, value) -> None:
        self.value = value.unpack() if value is not None else ()

    def return_dbus_error(self, name, message) -> None:
        self.error = (name, message)


@unittest.skipIf(GLib is None, "needs GLib and libsoup")
class SignInTests(Devices):
    def setUp(self) -> None:
        super().setUp()
        connect = self.root / "share/luma/connect"
        connect.mkdir(parents=True, mode=0o700)
        for folder in (self.root / "share/luma", connect):
            os.chmod(folder, 0o700)
        self.file = connect / "device.json"
        env = mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.root / "share"), "XDG_STATE_HOME": str(self.root / "state"),
                                           "LUMA_CONNECT_SYNC_KEYSTORE": f"file:{self.a.keystore.root}"})
        env.start()
        self.addCleanup(env.stop)
        self.signs_in(self.a.hub.registration)
        self.service = coedit_service.Service()
        if hasattr(self.service, "watch_sign_in"):
            self.service.watch_sign_in()
        self.told: list[tuple] = []
        self.service._signal = lambda to, name, value: self.told.append((to, name, value.unpack()))
        self.service._watch = lambda _sender: None
        self.addCleanup(self.service.pool.shutdown)
        ensure = mock.patch.object(coedit_service.Relay, "ensure", lambda _self: None)
        ensure.start()
        self.addCleanup(ensure.stop)
        self.socket = self.service.relay.connection = Socket()
        self.relay = self.service.relay

    def signs_in(self, registration, name: str = "Desk") -> None:
        new = self.file.with_suffix(".new")
        new.write_text(json.dumps({"device_id": registration.device, "token": registration.token, "hub": registration.hub, "name": name}))
        os.chmod(new, 0o600)
        new.rename(self.file)

    def other_account(self):
        device, token = enrol_fake(self.url, self.account + "-b", "Desk")
        return coedit_service.Hub(type(self.a.hub.registration)(device, token, self.url, "Desk")).registration

    def pump(self, seconds: float) -> None:
        context, end = GLib.MainContext.default(), time.monotonic() + seconds
        while time.monotonic() < end:
            while context.iteration(False):
                pass
            time.sleep(0.01)

    def call(self, app: str, method: str, *values, wait: float = 10) -> Reply:
        reply = Reply()
        kinds = {"Join": "(s)", "Leave": "(s)"}
        parameters = GLib.Variant(kinds.get(method, "(say)"), values)
        with mock.patch.object(coedit_service, "caller_app", lambda *_: app):
            self.service._call(None, ":1.7", None, None, method, parameters, reply)
        end = time.monotonic() + wait
        while reply.value is None and reply.error is None and time.monotonic() < end:
            self.pump(0.05)
        return reply

    def arrives(self, app: str, doc: str, text: bytes) -> list[tuple]:
        """The account's other device types ``text``: what this service tells the app."""
        self.told.clear()
        bundle = self.b.account.bundle()
        frame = {"t": "u", "r": coedit.room_id(bundle, app, doc), "f": self.b.hub.device,
                 "d": coedit.seal_frame(bundle, app, doc, "u", self.b.hub.device, text)}
        self.relay._message(self.socket, Soup.WebsocketDataType.TEXT, GLib.Bytes.new(json.dumps(frame).encode()))
        return [told for told in self.told if told[1] == "Message"]

    def stored(self) -> bytes | None:
        return coedit.Durable(self.b.engine).fetch(TABS, "tabs")[1]

    def opened(self) -> None:
        for app, doc in ((TABS, "tabs"), (NOTES, "page")):
            self.assertIsNotNone(self.call(app, "Join", doc).value)
            self.assertIsNone(self.call(app, "Send", doc, b"mine").error)
            self.assertEqual(len(self.arrives(app, doc, b"theirs")), 1)
        self.assertEqual(self.call(TABS, "Commit", "tabs", b"mine").value, ('{"saved": true, "state": ""}',))
        self.assertEqual([f["t"] for f in self.socket.sent], ["join", "u", "join", "u"])
        self.socket.sent.clear()

    def test_another_account_signs_in_while_a_page_is_open(self) -> None:
        self.opened()
        self.signs_in(self.other_account())
        self.pump(2)
        found = []
        for app, doc in ((TABS, "tabs"), (NOTES, "page")):
            if self.arrives(app, doc, b"theirs again"):
                found.append(f"{app} hears A's devices")
            if self.call(app, "Send", doc, b"typed under B").error is None:
                found.append(f"{app} may send")
        if any(f["t"] == "u" for f in self.socket.sent):
            found.append("A's devices were sent what was typed under B")
        self.call(TABS, "Commit", "tabs", b"typed under B")
        if self.stored() != b"mine":
            found.append("A's copy was written under B")
        self.assertEqual(found, [])
        self.assertEqual(self.socket.state, Soup.WebsocketState.CLOSED)
        refused = self.call(TABS, "Join", "tabs")
        self.assertIn("hasn't joined Sync", refused.error[1], "B's own sign-in answers")

    def test_an_app_can_tell_another_account_and_not_which(self) -> None:
        mark = json.loads(self.call(TABS, "Join", "tabs").value[0])["account"]
        self.assertRegex(mark, r"^[0-9a-f]{32}$")
        self.assertEqual(json.loads(self.call(TABS, "Join", "tabs").value[0])["account"], mark)
        marks = {coedit_service.account_mark(account, app) for account in ("one", "two") for app in (TABS, NOTES)}
        self.assertEqual(len(marks), 4)

    def test_signed_out_while_a_page_is_open(self) -> None:
        self.opened()
        self.file.unlink()
        self.pump(2)
        self.assertEqual(self.arrives(TABS, "tabs", b"theirs again"), [])
        self.assertIsNotNone(self.call(TABS, "Send", "tabs", b"typed signed out").error)
        self.assertEqual(self.socket.sent, [])

    def test_a_copy_still_waiting_is_not_written_after_the_switch(self) -> None:
        self.opened()
        go = threading.Event()
        self.addCleanup(go.set)
        self.service.pool.submit(go.wait)
        waiting = Reply()
        with mock.patch.object(coedit_service, "caller_app", lambda *_: TABS):
            self.service._call(None, ":1.7", None, None, "Commit", GLib.Variant("(say)", ("tabs", b"late")), waiting)
        self.signs_in(self.other_account())
        self.pump(2)
        go.set()
        self.pump(1)
        self.assertIn('"saved": false', waiting.value[0])
        self.assertEqual(self.stored(), b"mine")

    # -- let in, or asked, before the change and used after it
    def test_a_connection_and_a_frame_from_before_the_switch(self) -> None:
        self.opened()
        waiting = json.dumps({"t": "u", "r": self.service.rooms.by_doc[(TABS, "tabs")].room})
        self.signs_in(self.other_account())
        self.assertEqual(self.arrives(TABS, "tabs", b"queued before the notice"), [], waiting)
        self.assertEqual(self.socket.state, Soup.WebsocketState.CLOSED)

        relay, late = self.service.relay, Socket()      # B's connection is let in when A is signed in again
        late.set_keepalive_interval = late.set_max_incoming_payload_size = late.connect = lambda *_: None
        self.signs_in(self.a.hub.registration)
        session = mock.Mock(websocket_connect_finish=lambda _result: late)
        relay._connected(session, None, None)
        self.assertEqual(late.state, Soup.WebsocketState.CLOSED)
        self.assertIsNot(self.service.relay, relay)

    def test_ending_waits_for_nothing(self) -> None:
        self.opened()
        go = threading.Event()
        self.addCleanup(go.set)
        self.service.pool.submit(go.wait)               # a request of A's that hangs
        self.signs_in(self.other_account())
        self.told.clear()
        start = time.monotonic()
        self.assertTrue(self.service.follow_sign_in())
        self.assertLess(time.monotonic() - start, 1)
        self.assertEqual([json.loads(t[2][0])["state"] for t in self.told if t[1] == "Channel"], ["unavailable"])
        self.signs_in(self.a.hub.registration)          # and the next sign-in's requests don't queue behind it
        reply = self.call(TABS, "Join", "tabs", wait=5)
        self.assertEqual(coedit.unb64u(json.loads(reply.value[0])["state"]), b"mine")

    def test_the_keyring_is_locked_at_the_change(self) -> None:
        locked = coedit_service.KeystoreError("The keyring is locked or not running.")
        for next_one in (None, self.other_account()):
            self.signs_in(self.a.hub.registration)
            self.service.follow_sign_in()
            self.socket = self.service.relay.connection = Socket()
            self.relay = self.service.relay
            self.assertIsNotNone(self.call(TABS, "Join", "tabs").value)
            self.socket.sent.clear()
            with self.subTest(next_one), mock.patch.object(type(self.service.keys.keystore), "get", side_effect=locked):
                self.file.unlink() if next_one is None else self.signs_in(next_one)
                self.pump(1)
                self.assertEqual(self.socket.state, Soup.WebsocketState.CLOSED)
                self.assertEqual(self.arrives(TABS, "tabs", b"theirs"), [])
                self.assertIsNotNone(self.call(TABS, "Join", "tabs", wait=2).error, "answered, not left waiting")
                self.assertIsNotNone(self.call(TABS, "Send", "tabs", b"mine", wait=2).error)
            self.assertEqual(self.socket.sent, [])

    def test_killed_and_started_again_around_the_change(self) -> None:
        self.opened()
        self.call(TABS, "Commit", "tabs", b"mine")
        self.signs_in(self.other_account())             # killed before it looked; the next one starts under B
        self.service = coedit_service.Service()
        self.service._signal = lambda to, name, value: self.told.append((to, name, value.unpack()))
        self.service._watch = lambda _sender: None
        self.addCleanup(self.service.pool.shutdown)
        self.relay, self.socket = self.service.relay, Socket()
        self.relay.connection = self.socket
        self.assertIsNotNone(self.call(TABS, "Send", "tabs", b"typed under B").error)
        self.assertIsNotNone(self.call(TABS, "Commit", "tabs", b"typed under B").error)
        self.assertEqual(self.arrives(TABS, "tabs", b"theirs"), [])
        self.assertEqual((self.socket.sent, self.stored()), ([], b"mine"))

    # -- a device removed from the account
    def test_the_other_device_is_removed_while_a_page_is_open(self) -> None:
        self.opened()
        epoch = self.service.keys.bundle().epoch
        self.a.account.revoke(self.b.hub.device)
        self.service.follow_sync()
        self.assertIsNone(self.call(TABS, "Send", "tabs", b"after the removal").error)
        sent = self.socket.sent[-1]["d"]
        self.assertGreater(coedit.frame_epoch(sent), epoch)
        with self.assertRaises(Exception):
            coedit.open_frame(self.b.account.bundle(), TABS, "tabs", "u", self.a.hub.device, sent)
        self.assertEqual(self.arrives(TABS, "tabs", b"still typing"), [])
        self.assertEqual(self.socket.state, Soup.WebsocketState.OPEN, "this device goes on")

    def test_a_device_removed_and_added_again_is_heard(self) -> None:
        self.opened()
        self.a.account.revoke(self.b.hub.device)
        self.service.follow_sync()
        # The same device id signs in again and is let in with a code; that makes no new account key.
        device, token = enrol_fake(self.url, self.account, "Surface", self.b.hub.device)
        self.b = make_device("Surface", self.url, device, token, self.root / "Surface")
        self.b.account.register()
        self.b.account.request_join()
        self.a.account.join_requests()
        code = self.b.account.join_view().code
        self.a.account.approve(self.a.account.join_requests()[0]["id"], code)
        self.b.account.confirm_join(True)
        self.b.account.refresh()
        self.assertIn(device, self.a.account.members())
        self.service.follow_sync()
        self.service.keys.read_at = -100
        self.assertIsNotNone(self.call(NOTES, "Join", "page").value)
        self.assertEqual(len(self.arrives(NOTES, "page", b"typed on it")), 1)

    def test_this_device_is_removed_while_a_page_is_open(self) -> None:
        self.opened()
        self.a.account.forget()                         # what Sync does then
        self.service.follow_sync()
        self.assertEqual(self.socket.state, Soup.WebsocketState.CLOSED)
        self.assertIsNotNone(self.call(TABS, "Send", "tabs", b"typed after").error)
        self.assertEqual(self.arrives(TABS, "tabs", b"theirs"), [])

    # -- one account, two devices, nothing changes
    def test_two_devices_of_one_account_notice_nothing(self) -> None:
        self.opened()
        for number in range(30):
            self.assertIsNone(self.call(NOTES, "Send", "page", f"key {number}".encode()).error)
            self.assertEqual([bytes(t[2][1]) for t in self.arrives(NOTES, "page", f"other {number}".encode())], [f"other {number}".encode()])
            if number % 10 == 5:
                self.service.follow_sync()              # Sync's cycle, the file written again, a locked keyring
                self.signs_in(self.a.hub.registration)
                with mock.patch.object(type(self.service.keys.keystore), "get", side_effect=coedit_service.KeystoreError("locked")):
                    self.service.follow_sync()
        bundle = self.b.account.bundle()
        typed = [coedit.open_frame(bundle, NOTES, "page", "u", self.a.hub.device, f["d"]) for f in self.socket.sent if f["t"] == "u"]
        self.assertEqual(typed, [f"key {number}".encode() for number in range(30)])
        self.assertIs(self.service.relay, self.relay)
        self.assertEqual(self.socket.state, Soup.WebsocketState.OPEN)
        self.assertEqual([t for t in self.told if t[1] == "Channel"], [])

    def test_the_hub_is_away_or_the_network_changes(self) -> None:
        self.opened()
        rooms = self.service.rooms
        self.socket.get_close_code = lambda: 1006
        self.relay._closed(self.socket)
        self.assertIsNone(self.call(NOTES, "Send", "page", b"typed offline").error)
        self.assertIs(self.service.rooms, rooms)
        again = Socket()
        again.set_keepalive_interval = again.set_max_incoming_payload_size = again.connect = lambda *_: None
        self.relay._connected(mock.Mock(websocket_connect_finish=lambda _result: again), None, None)
        self.assertEqual([f["t"] for f in again.sent], ["join", "join"])
        self.told.clear()
        self.service.frame({"t": "joined", "r": rooms.by_doc[(NOTES, "page")].room, "peers": [self.b.hub.device]})
        self.assertEqual([t[1] for t in self.told], ["Peers"], "the app then asks for, and gives, what the other lacks")
        GLib.source_remove(self.relay.retry_source)
        self.relay.retry_source = 0

    def test_a_new_name_or_an_unreadable_file_ends_nothing(self) -> None:
        self.opened()
        self.signs_in(self.a.hub.registration, "Kitchen")
        self.pump(1)
        with mock.patch("pathlib.Path.stat", side_effect=OSError(24, "Too many open files")):
            self.pump(0.2)
            self.assertIsNone(self.call(TABS, "Send", "tabs", b"mine").error)
        self.assertEqual(len(self.arrives(TABS, "tabs", b"theirs")), 1)
        self.assertEqual(self.socket.state, Soup.WebsocketState.OPEN)


for _name in [n for n in dir(Devices) if n.startswith("test_")]:
    setattr(SignInTests, _name, None)       # they run in test_coedit
del Devices

if __name__ == "__main__":
    unittest.main()
