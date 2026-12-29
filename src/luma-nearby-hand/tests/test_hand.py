# SPDX-License-Identifier: Apache-2.0
import hashlib
import threading
from pathlib import Path

import pytest

from luma_nearby_hand.hand import Receiver, Sender, State, safe_name
from luma_nearby_hand.transport import Identity, Stream, TlsTransport


def node(tmp: Path, name: str, answer="accept", reach="everyone", serve=True):
    st = State(tmp / name)
    st.d["name"] = name
    st.set_reach(reach)
    ident = Identity(tmp / name)
    tr = TlsTransport(ident, 0, "127.0.0.1")
    asked = []
    notes = []

    def ask(offer, peer):
        asked.append((offer, peer))
        return answer

    recv = Receiver(st, tr, ask, notify=lambda t, b: notes.append((t, b)), dest=tmp / name / "Downloads")
    if serve:
        tr.serve(recv.on_stream)
    return st, tr, recv, asked, notes


def test_send_files_text_link_and_folder(tmp_path):
    _, rtr, recv, asked, notes = node(tmp_path, "r")
    st, str_, _, _, _ = node(tmp_path, "s", serve=False)
    big = tmp_path / "big.bin"
    big.write_bytes(bytes(range(256)) * 20000)
    (tmp_path / "dir" / "sub").mkdir(parents=True)
    (tmp_path / "dir" / "sub" / "a.txt").write_text("hi")
    res = Sender(st, str_).send(("127.0.0.1", rtr.port), rtr.ident.id, [str(big), str(tmp_path / "dir")],
                                ["hello"], ["https://example.org"])
    assert res["outcome"] == "sent"
    out = tmp_path / "r" / "Downloads"
    assert (out / "big.bin").read_bytes() == big.read_bytes()
    assert (out / "dir" / "sub" / "a.txt").read_text() == "hi"
    assert asked and asked[0][1]["verified"] is False  # Everyone always asks, unverified
    assert "hello" in notes[0][1] and "not verified" in notes[0][0]


def test_control_stream_not_closed_under_its_reader(tmp_path, monkeypatch):
    # The receiver's control reader waits for the sender's bye. Closing the stream while that thread still
    # reads it frees the fd number: the next open() (the landed file) reuses it and the reader's TLS read
    # takes a 5-byte record header out of that file. Hold the bye back so the window is always open.
    _, rtr, recv, _, _ = node(tmp_path, "r")
    st, str_, _, _, _ = node(tmp_path, "s", serve=False)
    reading, closed_while_read, closed = set(), [], threading.Event()
    read_control, close, send = Receiver.read_control, Stream.close, Stream.send

    def tracked_read(self, s, *args):
        reading.add(id(s))
        try:
            return read_control(self, s, *args)
        finally:
            reading.discard(id(s))

    def tracked_close(self):
        if id(self) in reading:
            closed_while_read.append(self.kind)
        if self.kind == "C" and self.sock.getsockname()[1] == rtr.port:
            closed.set()
        close(self)

    def late_bye(self, obj):
        if obj.get("t") == "bye":
            closed.wait(1)
        send(self, obj)

    monkeypatch.setattr(Receiver, "read_control", tracked_read)
    monkeypatch.setattr(Stream, "close", tracked_close)
    monkeypatch.setattr(Stream, "send", late_bye)
    f = tmp_path / "f.bin"
    f.write_bytes(bytes(range(256)) * 100)
    assert Sender(st, str_).send(("127.0.0.1", rtr.port), rtr.ident.id, [str(f)])["outcome"] == "sent"
    assert closed.wait(5)
    assert closed_while_read == []
    assert (tmp_path / "r" / "Downloads" / "f.bin").read_bytes() == f.read_bytes()


def test_block_then_refused(tmp_path):
    rst, rtr, recv, asked, _ = node(tmp_path, "r", answer="block")
    st, str_, _, _, _ = node(tmp_path, "s", serve=False)
    f = tmp_path / "f.txt"
    f.write_text("x")
    s = Sender(st, str_)
    assert s.send(("127.0.0.1", rtr.port), None, [str(f)])["outcome"] == "declined"
    with pytest.raises(ConnectionError):
        s.send(("127.0.0.1", rtr.port), None, [str(f)])
    assert len(asked) == 1
    # Settings lists it by the name it gave and can let it in again: then it asks like anyone.
    assert rst.trusted() == [{"id": str_.ident.id, "name": "s", "kind": "computer", "trust": "blocked"}]
    assert rst.unblock(str_.ident.id) and not rst.unblock(str_.ident.id)
    assert rst.trusted() == []
    assert s.send(("127.0.0.1", rtr.port), None, [str(f)])["outcome"] == "declined"
    assert len(asked) == 2


def test_a_contact_asks_while_everyone_can_send_and_can_be_forgotten(tmp_path):
    rst, rtr, recv, asked, _ = node(tmp_path, "r", reach="contacts")
    st, str_, _, _, _ = node(tmp_path, "s", serve=False)
    f = tmp_path / "f.txt"
    f.write_text("x")
    s = Sender(st, str_)
    s.send(("127.0.0.1", rtr.port), None, code=recv.show_code(), save="contact")
    rst.d["ask_first"] = False
    assert s.send(("127.0.0.1", rtr.port), None, [str(f)])["outcome"] == "sent" and not asked
    rst.set_reach("everyone")  # ask first is always on here, for contacts too
    assert s.send(("127.0.0.1", rtr.port), None, [str(f)])["outcome"] == "sent" and len(asked) == 1
    rst.set_reach("contacts")
    assert [d["trust"] for d in rst.trusted()] == ["contact"]
    assert rst.forget(str_.ident.id) and rst.trusted() == []
    with pytest.raises(ConnectionError):
        s.send(("127.0.0.1", rtr.port), None, [str(f)])


def test_reach_my_devices_refuses_stranger_then_code_pairs(tmp_path):
    rst, rtr, recv, asked, _ = node(tmp_path, "r", reach="my-devices")
    st, str_, _, _, _ = node(tmp_path, "s", serve=False)
    f = tmp_path / "f.txt"
    f.write_text("x")
    s = Sender(st, str_)
    with pytest.raises(ConnectionError):
        s.send(("127.0.0.1", rtr.port), None, [str(f)])
    code = recv.show_code()
    wrong = "000000" if code != "000000" else "111111"
    with pytest.raises(ConnectionError):
        s.send(("127.0.0.1", rtr.port), None, code=wrong, save="device")
    code = recv.show_code()
    assert s.send(("127.0.0.1", rtr.port), None, code=code, save="device")["outcome"] == "paired"
    assert rst.trust(str_.ident.id) == "my-device" and st.trust(rtr.ident.id) == "my-device"
    assert s.send(("127.0.0.1", rtr.port), rtr.ident.id, [str(f)])["outcome"] == "sent"
    assert not asked  # my devices never ask


def test_resume_after_cancel(tmp_path):
    _, rtr, recv, _, _ = node(tmp_path, "r")
    st, str_, _, _, _ = node(tmp_path, "s", serve=False)
    big = tmp_path / "big.bin"
    big.write_bytes(hashlib.sha256(b"x").digest() * 400000)  # 12.8 MB
    s = Sender(st, str_)
    cancel = threading.Event()
    seen = []

    def prog(done, total):
        seen.append(done)
        if done > 0:
            cancel.set()

    oid = "ab" * 16
    first = s.send(("127.0.0.1", rtr.port), rtr.ident.id, [str(big)], offer_id=oid, on_progress=prog, cancel=cancel)
    assert first["outcome"] == "cancelled"
    res = s.send(("127.0.0.1", rtr.port), rtr.ident.id, [str(big)], offer_id=oid)
    assert res["outcome"] == "sent"
    assert (tmp_path / "r" / "Downloads" / "big.bin").read_bytes() == big.read_bytes()


def test_wrong_pinned_key_refused(tmp_path):
    _, rtr, _, _, _ = node(tmp_path, "r")
    st, str_, _, _, _ = node(tmp_path, "s", serve=False)
    with pytest.raises(Exception, match="does not match"):
        Sender(st, str_).send(("127.0.0.1", rtr.port), "0" * 64, texts=["x"])


def test_everyone_reverts_after_ten_minutes(tmp_path):
    st = State(tmp_path / "a")
    st.set_reach("contacts")
    st.set_reach("everyone")
    assert st.d["reverts_at"] > 0
    st.d["reverts_at"] = 1
    assert st.reach == "contacts"
    tv = State(tmp_path / "tv", "tv")
    tv.set_reach("everyone")
    assert tv.d["reverts_at"] == 0


@pytest.mark.parametrize("bad", ["/etc/passwd", "../x", "a/../b", "a\\b", "", "a//b"])
def test_unsafe_names(bad):
    with pytest.raises(ValueError):
        safe_name(bad)
